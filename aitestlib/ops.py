"""意图命令的共享实现：CLI batch 与 MCP 共用同一份语义。"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

from .duration import parse_wait_seconds
from .report import format_dump, format_requests
from .scenario import CONTROL_ACTIONS, execute_action, observe

_FULL_DIR = os.path.join(tempfile.gettempdir(), "aitest-full")


def _write_full(text: str) -> str:
    os.makedirs(_FULL_DIR, exist_ok=True)
    path = os.path.join(_FULL_DIR, f"{int(time.time() * 1000)}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def emit_long(text: str, limit: int, emit=print):
    """长输出截断并落盘全文：agent 需要细节时直接读文件，不必二次取数。

    `AITEST_FULL=1` 关闭截断（CI/本地调试用）。
    """
    if os.environ.get("AITEST_FULL") or len(text) <= limit:
        emit(text)
        return
    path = _write_full(text)
    emit(text[:limit] + f"\n…(truncated {limit}/{len(text)}；全文 {path}；AITEST_FULL=1 关闭截断)")


def _split_quoted(text: str) -> list[str]:
    """按空格切分，引号内的空格保留（Windows 路径带空格时常用）。"""
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in "\"'":
            quote = ch
        elif ch.isspace():
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def control_argument(action: str, text: str):
    if text.startswith("{"):
        return json.loads(text)
    if action in ("radio", "switch"):
        raise ValueError(f"{action} 需要 JSON 控件配置")
    if action == "paginate" and text.isascii() and text.isdecimal():
        return int(text)
    return text


async def run_lines(eng, lines: list[str], emit=print, *, keep_going: bool = False,
                    allow_irreversible: bool = False, on_step=None,
                    stop_requested: asyncio.Event | None = None) -> dict:
    """执行一批意图命令，返回 {'mark', 'writes', 'errors'}。"""
    mark = eng.mark()
    errors: list[str] = []
    last_action_mark = mark
    for index, raw in enumerate(lines, 1):
        if stop_requested and stop_requested.is_set():
            break
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(" ", 1)
        cmd, rest = parts[0], (parts[1] if len(parts) > 1 else "")
        if on_step:
            on_step(index, cmd)
        try:
            if cmd in {"goto", "click", "fill", "fillrow", "select", "selectrow", "open", "submit",
                       "cancel", "esc", "api", "js", "upload", "checkbox", "component", *CONTROL_ACTIONS}:
                last_action_mark = eng.mark()
            if cmd == "dump":
                emit(format_dump(await eng.dump()))
            elif cmd == "component":
                await execute_action(eng, "component", json.loads(rest))
                emit(f"✓ component {rest[:60]}")
            elif cmd in ("goto", "click"):
                arg = json.loads(rest) if cmd == "click" and rest.startswith("{") else rest
                await execute_action(eng, cmd, arg)
                emit(f"✓ {cmd} {rest}")
            elif cmd in ("fill", "fillrow", "select", "selectrow"):
                action = cmd.removesuffix("row")
                if rest.startswith("{"):
                    arg = json.loads(rest)
                    label = arg.get("row") or "、".join(arg)
                else:
                    label, value = rest.split(" ", 1)
                    key = "option" if action == "select" else "value"
                    arg = {"row": label, key: value} if cmd.endswith("row") else {label: value}
                await execute_action(eng, action, arg)
                emit(f"✓ {cmd} {label}")
            elif cmd == "checkbox":
                await execute_action(eng, cmd, json.loads(rest))
                emit("✓ checkbox")
            elif cmd in CONTROL_ACTIONS:
                await execute_action(eng, cmd, control_argument(cmd, rest))
                emit(f"✓ {cmd}")
            elif cmd == "open":
                row_text, action = rest.rsplit(" ", 1)
                await execute_action(eng, cmd, {"row": row_text, "action": action}, conditioned=True)
                emit(f"✓ open {row_text} → {action}")
            elif cmd in ("submit", "cancel", "esc"):
                await execute_action(eng, cmd)
                emit(f"✓ {cmd}")
            elif cmd == "upload":
                label, path = _split_quoted(rest)
                await execute_action(eng, cmd, {"label": label, "file": path})
                emit(f"✓ upload {os.path.basename(path)}")
            elif cmd in ("sleep", "wait"):
                await asyncio.sleep(parse_wait_seconds(rest))
            elif cmd == "shot":
                bits = _split_quoted(rest)
                path = bits[0] if bits and bits[0] else os.path.join(tempfile.gettempdir(), "aitest-shot.png")
                sel = bits[1] if len(bits) > 1 and bits[1] else None
                p = await eng.shot(path, selector=sel)
                emit(f"📷 {p}" + (f"  ({sel})" if sel else ""))
            elif cmd == "api":
                body = None
                method, _, remainder = rest.partition(" ")
                remainder = remainder.strip()
                if remainder[:1] in ('"', "'"):
                    # path 里带 & 时习惯加引号，这里吞掉引号
                    quote = remainder[0]
                    end = remainder.find(quote, 1)
                    if end > 0:
                        path, tail = remainder[1:end], remainder[end + 1:].strip()
                    else:
                        path, tail = remainder[1:], ""
                else:
                    path, _, tail = remainder.partition(" ")
                    path, tail = path.strip(), tail.strip()
                if tail:
                    body = json.loads(tail)
                res = await eng.api(method, path, body)
                emit(f"◆ {res['status']} {method} {path}")
                emit_long(res["body"], 600, emit)
            elif cmd == "requests":
                if rest.strip() in ("full", "all"):
                    emit(format_requests(eng.since(mark), limit=80, post_width=2000, resp_width=1200))
                else:
                    emit(format_requests(eng.since(mark)))
            elif cmd == "network":
                spec = json.loads(rest) if rest else {}
                emit(json.dumps(eng.network(mark, **spec), ensure_ascii=False))
            elif cmd == "table":
                spec = json.loads(rest) if rest.startswith("{") else {"query": rest}
                emit(json.dumps(await eng.table(**spec), ensure_ascii=False))
            elif cmd == "js":
                emit_long(json.dumps(await eng.ev(rest), ensure_ascii=False), 1500, emit)
            elif cmd in ("find", "options"):
                if cmd == "options":
                    spec = json.loads(rest) if rest.startswith("{") else {"label": rest}
                    result = await eng.options(**spec)
                else:
                    result = await eng.find(rest)
                emit(json.dumps(result, ensure_ascii=False))
            elif cmd == "console":
                emit(json.dumps(eng.console[-10:], ensure_ascii=False, indent=1))
            elif cmd == "expect":
                parts = rest.split(" ", 1)
                if rest.startswith("{"):
                    spec = json.loads(rest)
                elif parts[0] == "no_write":
                    spec = {"no_write": True}
                elif len(parts) == 2 and parts[0] in ("error", "notification", "message", "text", "route", "layer", "tooltip"):
                    spec = {parts[0]: parts[1]}
                else:
                    spec = rest
                observe_mark = mark if isinstance(spec, dict) and spec.get("no_write") else last_action_mark
                _, fails = await observe(eng, spec, observe_mark, timeout=1.5)
                if fails:
                    raise RuntimeError("；".join(fails))
                emit(f"✓ expect {rest[:80]}")
            elif cmd == "files":
                from . import scenario as sc
                data = sc.load(rest)
                why = sc.validate(data, allow_irreversible=allow_irreversible)
                if why:
                    raise ValueError(why)
                res = await sc.run(eng, data, shots_dir=data.get("shots_dir"), verbose=False,
                                   stop_requested=stop_requested,
                                   stop_on_fail=not keep_going, allow_irreversible=allow_irreversible)
                if data.get("report"):
                    emit(sc.write_report(res, data["report"], data.get("name", rest)))
                if bad := next((r for r in res if not r["ok"]), None):
                    raise RuntimeError(f"#{bad['index']} {bad['action']}：{'；'.join(bad['fails'])}")
                emit(f"✓ files {len(res)} 步通过")
            else:
                raise ValueError(f"未知命令 {cmd}")
        except Exception as e:
            errors.append(f"第 {index} 行 {cmd}: {str(e)[:200]}")
            emit(f"✗ {errors[-1]}")
            if not keep_going:
                break
    return {"mark": mark, "writes": eng.writes_since(mark), "errors": errors}
