"""AI 起草断言：从"当前观测"批量生成候选断言。

关键分寸：
  · 观测型断言（列名/行数/必填/请求参数/提示语）可以自动生成 —— 它防**回归**。
  · 语义断言（业务对错）推不出来 —— 必须来自契约/PRD/diff，由 AI 起草、人确认。

所以这里生成的全部带 `# [auto]` 标记，并明确写着"只防回归，不证明正确"。
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlsplit

from .web_semantics import http_origin

HEADER = """# 由 `aitest suggest` 生成的候选断言。
# [auto] = 从当前观测推导，只证明"和刚才一样"，不证明"业务正确"。
# 语义断言（额度关系、唯一性、权限、金额规则）必须另外从契约/PRD 补，人工确认。
"""


def _q(v: str) -> str:
    return '"' + str(v).replace('"', '\\"') + '"'


def candidates(rec: dict) -> list[str]:
    """从一步的证据里推导候选断言。"""
    out: list[str] = []
    ev = rec.get("evidence") or {}
    snap = ev.get("snapshot") or {}
    act = rec.get("action")
    arg = rec.get("arg")

    if act == "goto" and snap.get("route"):
        out.append(f"  - expect: {{route: {_q(snap['route'].lstrip('#'))}}}  # [auto]")

    if act in ("filter", "click") and snap.get("table"):
        out.append(f"  - expect: {{rows: {snap['table'].get('rowCount', 0)}}}  # [auto]")

    reqs = [r for r in (ev.get("requests") or []) if r.get("method") != "OPTIONS"]
    if reqs:
        r = reqs[-1]
        path = urlsplit(r["url"]).path
        bits = [f"method: {r['method']}", f"path_exact: {_q(path)}"]
        if origin := http_origin(r["url"]):
            bits.append(f"origin: {_q(origin)}")
        if r.get("status") is not None:
            bits.append(f"status: {r['status']}")
        out.append("  - expect: {request: {" + ", ".join(bits) + "}}  # [auto] 抓请求")

    layer = snap.get("layer") or {}
    if act == "open" and layer.get("fields"):
        required = [f["label"] for f in layer["fields"] if f.get("required")]
        if required:
            inner = ", ".join(f"{_q(l)}: {{required: true}}" for l in required[:6])
            out.append(f"  - expect: {{field: {{{inner}}}}}  # [auto] 必填标记")
    if act == "open" and (layer.get("table") or {}).get("rowCount") is not None:
        out.append(f"  - expect: {{layer_rows: {layer['table']['rowCount']}}}  # [auto]")

    if act == "submit":
        if ev.get("errors"):
            out.append(f"  - expect: {{error: {_q(ev['errors'][0][:40])}}}  # [auto] 行内校验")
        elif ev.get("notifications"):
            out.append(f"  - expect: {{notification: {_q(ev['notifications'][0][:40])}}}  # [auto]")
        if rec.get("wrote"):
            out.append("  # ⚠ 这一步产生了写请求，自动断言无法判断对错，请手写 rollback 与结果断言")
        else:
            out.append("  - expect: {no_write: true}  # [auto]")

    return out


async def run(engine, scenario: dict, out_path: str, allow_irreversible: bool = False) -> str:
    from . import scenario as sc

    res = await sc.run(engine, scenario, verbose=False, allow_irreversible=allow_irreversible, full_snapshot=True)
    steps_yaml: list[str] = []
    for rec in res:
        name, arg = rec["action"], rec["arg"]
        # 原步骤回写
        if name == "dump":
            steps_yaml.append("  - dump")
        elif isinstance(arg, dict):
            inner = ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in arg.items())
            steps_yaml.append(f"  - {name}: {{{inner}}}")
        elif arg is None:
            steps_yaml.append(f"  - {name}")
        else:
            steps_yaml.append(f"  - {name}: {json.dumps(arg, ensure_ascii=False)}")
        steps_yaml.extend(candidates(rec))

    body = HEADER + f"name: {scenario.get('name', 'suggested')}\nmutates: {str(bool(scenario.get('mutates'))).lower()}\nsteps:\n" + "\n".join(steps_yaml) + "\n"
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(body)
    return out_path
