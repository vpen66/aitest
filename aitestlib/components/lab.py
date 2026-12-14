"""组件实验台：抓结构特征、出配方草案、按配方验证。

设计原则：学习结果必须落成可回放的 YAML，人只负责确认证据；
草案只是骨架，真正入库前要跑通一次（`lab` 不带 --draft）。
"""
from __future__ import annotations

import asyncio
import json
import time
import os
from uuid import uuid4

import yaml

from . import registry, runner
from .registry import Recipe, find_recipe, load_all, rank_all


async def control_expr(engine, *, label: str | None = None, selector: str | None = None,
                       kind: str = "select") -> str:
    from ..engine import _control_js

    if selector:
        return f"document.querySelector({json.dumps(selector)})"
    if not label:
        raise ValueError("需要 --label 或 --selector 指定控件")
    return _control_js(label, kind, None)


async def inspect(engine, expr: str) -> dict | None:
    return await engine.ev(f"""(() => {{
      const el = {expr};
      if (!el) return null;
      // role=combobox 常常就长在输入框自己身上，先按组件类名找根，再退到 role。
      const near = el.closest('[class*=select], [class*=picker], [class*=date-editor], [class*=tree], '
        + '[class*=cascader], [class*=dropdown]') || el.closest('[role=combobox]') || el;
      window.__ait.comp = near;
      return {{structure: window.__ait.componentInfo(el),
               root: window.__ait.componentInfo(near),
               chain: window.__ait.componentChain(el),
               value: window.__ait.componentValue(near)}};
    }})()""")


def rank(chain: list[dict] | None) -> list[dict]:
    recipes = load_all()
    best: dict[str, dict] = {}
    for item in chain or []:
        for score, recipe in rank_all(recipes, item["info"]):
            current = best.get(recipe.name)
            if current is None or score > current["score"]:
                best[recipe.name] = {"recipe": recipe.name, "score": score, "library": recipe.library,
                                     "component": recipe.component, "family": recipe.family,
                                     "pitfalls": recipe.pitfalls}
    return sorted(best.values(), key=lambda item: item["score"], reverse=True)


def draft(component: str, library: str, info: dict, url: str = "", kind: str | None = None) -> dict:
    """按结构特征给一份配方骨架；steps 用语义动作，入库前要先跑通。"""
    kind = kind or component
    keywords = ("select", "picker", "date-editor", "tree", "cascader", "dropdown", "upload", "dialog")
    classes = [name for name in (info.get("classes") or []) if not name.startswith(("css-", "is-"))]
    # 优先取"像组件"的类名；同类里取最长（el-date-editor--time 比 el-date-editor 更具体）。
    semantic = sorted((name for name in classes if any(word in name for word in keywords)),
                      key=len, reverse=True)
    classes = semantic[:1] or classes[:2]
    match: dict = {}
    if classes:
        match["any_class"] = classes
    role = info.get("role") or next(iter(info.get("innerRoles") or []), "")
    if role:
        match["any_role"] = [role]
    root_selector = "." + classes[0] if classes else (info.get("tag") or "div")
    if kind in ("date-picker", "date", "daterange") or "picker" in kind or "time" in kind:
        steps = [{"open": {"click": "input"}}, {"type": "{{value}}"}, {"press": "Enter"}, {"close": True}]
        verify = {"value": "{{value}}"}
    elif kind in ("select", "tree-select", "cascader", "tree", "cascade"):
        steps = [{"open": True}, {"expand": True}, {"pick": "{{option}}"}]
        verify = {"value": "{{option}}"}
    else:
        steps = [{"open": True}]
        verify = {}
    return {
        "component": {"date": "date-picker", "tree": "tree-select", "cascade": "cascader"}.get(kind, kind),
        "library": library,
        "family": "picker" if ("picker" in kind or "date" in kind or "time" in kind) else "combobox",
        "description": f"由 aitest lab 从结构生成（{url or '当前页面'}）",
        "match": match or {"any_tag": [info.get("tag") or "div"]},
        "root": {"closest": root_selector},
        "steps": steps,
        "verify": verify,
        "pitfalls": [],
    }


def to_yaml(recipe: dict) -> str:
    return yaml.safe_dump(recipe, allow_unicode=True, sort_keys=False)


async def verify(engine, recipe: Recipe, expr: str, *, value: str, label: str = "") -> dict:
    return await runner.run(engine, recipe, control_expr=expr, option=value, value=value, label=label)


def by_name(name: str) -> Recipe | None:
    return next((recipe for recipe in load_all() if recipe.name == name), None)


KIND_SELECTORS = {
    "select": ".el-select, .ant-select",
    "tree-select": ".el-tree-select, .ant-select[class*=tree]",
    "date-picker": ".el-date-editor--date, .ant-picker",
    "time-picker": ".el-date-editor--time",
    "cascader": ".el-cascader, .ant-cascader",
}


async def _wait_count(engine, selector: str, timeout: float = 8.0) -> int:
    """SPA 文档页 goto 之后控件是异步渲染的，等它出现再数。"""
    end = time.time() + timeout
    while True:
        count = await engine.ev(f"document.querySelectorAll({json.dumps(selector)}).length") or 0
        if count or time.time() >= end:
            return int(count)
        await asyncio.sleep(0.3)


async def _mark(engine, selector: str, index: int, mark: str) -> dict | None:
    return await engine.ev(f"""(() => {{
      const el = document.querySelectorAll({json.dumps(selector)})[{index}];
      if (!el) return null;
      el.setAttribute('data-aitest-lab', {json.dumps(mark)});
      return window.__ait.componentInfo(el);
    }})()""")


def _control_of(mark: str) -> str:
    return f"document.querySelector('[data-aitest-lab=\"{mark}\"]')"


async def _unmark(engine, mark: str):
    await engine.ev(f"""(() => {{
      const el = document.querySelector('[data-aitest-lab=\"{mark}\"]');
      if (el) el.removeAttribute('data-aitest-lab');
      return true;
    }})()""")


async def _column_option(engine) -> str:
    """级联取当前列的第一个可用项（不会拿到上一级的兄弟节点）。"""
    options = await engine.ev("window.__ait.componentCascaderOptions()") or []
    usable = [item["text"] for item in options if not item.get("disabled") and item["text"].strip()]
    if not usable:
        raise RuntimeError("级联当前列没有可用选项")
    return usable[0]


async def _first_option(engine, exclude=None) -> str:
    options = await engine.ev("window.__ait.componentOptionList()") or []
    banned = {item.strip() for item in (exclude or set())}
    usable = [item["text"] for item in options if not item.get("disabled") and item["text"].strip() not in banned]
    if not usable:
        raise RuntimeError("没读到可用选项")
    return usable[0]


async def _sample_value(engine, kind: str, mark: str) -> tuple[str, str]:
    """给不同类型推导一个"能选的值"：下拉读第一个可用选项，日期/时间用固定值。"""
    if kind in ("select", "tree-select"):
        await engine.ev(f"(() => {{ window.__ait.comp = {_control_of(mark)}; return true }})()")
        await runner._open(engine, True)
        await runner._expand(engine)
        options = await engine.ev("window.__ait.componentOptionList()") or []
        await engine.press("Escape")
        await asyncio.sleep(0.2)
        usable = [item["text"] for item in options if not item.get("disabled")]
        if not usable:
            raise RuntimeError("没读到可用选项")
        return usable[0], f"选项 {len(usable)} 个"
    if kind == "cascader":
        await engine.ev(f"(() => {{ window.__ait.comp = {_control_of(mark)}; return true }})()")
        await runner._open(engine, True)
        first = await _column_option(engine)
        await runner._pick_one(engine, first)
        await asyncio.sleep(0.35)
        second = await _column_option(engine)
        await runner._pick_one(engine, second)
        await asyncio.sleep(0.35)
        await engine.press("Escape")
        await asyncio.sleep(0.2)
        return f"{first}/{second}", "两级路径"
    if kind == "date-picker":
        today = await engine.ev("(() => { const d = new Date(); const p = n => String(n).padStart(2, '0'); "
                                "return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) })()")
        return str(today), "今天"
    if kind == "time-picker":
        return "09:30", "固定时间"
    raise RuntimeError(f"「{kind}」还不支持自动取值，需要人工补步骤")


async def learn(engine, *, url: str = "", components: list[str], limit: int = 2,
                out_dir: str = "", library: str = "learned") -> list[dict]:
    """批量学习：按组件类名找 demo → 出草案 → 自动取值验证 → 写配方 + 报告。"""
    if url:
        await engine.goto(url)
    rows: list[dict] = []
    for kind in components:
        selector = KIND_SELECTORS.get(kind)
        if not selector:
            rows.append({"kind": kind, "label": "", "value": "", "ok": False,
                         "error": "暂不支持自动学习，需要人工补步骤"})
            continue
        count = await _wait_count(engine, selector)
        for index in range(min(int(count), max(1, limit))):
            mark = f"lab-{kind}-{index}-{uuid4().hex[:6]}"
            info = await _mark(engine, selector, index, mark)
            if not info:
                continue
            label = (info.get("text") or info.get("name") or f"{kind}#{index}")[:40]
            page_before = await engine.ev("location.href")
            draft_data = draft(kind, library, info, url or "", kind=kind)
            row = {"kind": kind, "label": label, "value": "", "ok": False, "error": "", "path": ""}
            try:
                value, _ = await _sample_value(engine, kind, mark)
                row["value"] = value
                await runner.run(engine, registry.recipe_from_dict(draft_data), control_expr=_control_of(mark),
                                 option=value, value=value, label=label)
                row["ok"] = True
                row["path"] = _write_recipe(out_dir, library, kind, draft_data)
            except RuntimeError as exc:
                row["error"] = str(exc)[:200]
                row["path"] = _write_recipe(os.path.join(out_dir, "drafts") if out_dir else "", "", kind,
                                            draft_data, suffix=f"-{index}")
            finally:
                page_after = await engine.ev("location.href")
                if not row["ok"] and page_after != page_before:
                    row["error"] = (row["error"] + "；" if row["error"] else "") + \
                                   f"页面已跳转到 {str(page_after)[:60]}（点击落空打到了链接）"
                await _unmark(engine, mark)
            rows.append(row)
    return rows


def _write_recipe(out_dir: str, library: str, kind: str, data: dict, suffix: str = "") -> str:
    if not out_dir:
        return ""
    directory = os.path.join(out_dir, library) if library else out_dir
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{kind}{suffix}.yaml")
    # 同一种组件学到多份时不要互相覆盖：select.yaml、select-2.yaml…
    index = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{kind}{suffix}-{index}.yaml")
        index += 1
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(to_yaml(data))
    return path


def learn_report(rows: list[dict], url: str) -> str:
    ok = sum(1 for row in rows if row["ok"])
    lines = [f"# lab learn · {url or '当前页面'}", "",
             f"学会：**{ok}/{len(rows)}**", "",
             "| 组件 | 控件 | 取值 | 结果 | 备注 |", "|---|---|---|---|---|"]
    for row in rows:
        status = "PASS" if row["ok"] else "FAIL"
        note = row["error"] or row.get("path") or ""
        lines.append(f"| {row['kind']} | {row['label']} | {row['value']} | {status} | {note} |")
    return "\n".join(lines) + "\n"
