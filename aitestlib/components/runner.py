"""配方执行器：把配方的语义步骤翻成 engine 的鼠标/键盘/回读动作。"""
from __future__ import annotations

import asyncio
import json

from ..duration import parse_wait_seconds

STEPS = {"open", "type", "pick", "press", "wait", "close", "expand"}


class RecipeError(RuntimeError):
    """配方执行失败：调用方应回退到旧启发式，并把这次 miss 记下来。"""


def _fill(template, values: dict):
    """把 {{name}} 占位符替换掉；非字符串原样返回。"""
    if isinstance(template, str):
        for key, value in values.items():
            template = template.replace("{{" + key + "}}", str(value))
        return template
    if isinstance(template, dict):
        return {key: _fill(value, values) for key, value in template.items()}
    if isinstance(template, list):
        return [_fill(item, values) for item in template]
    return template


async def _pin_root(engine, recipe, control_expr: str) -> dict | None:
    """把控件根钉到 window.__ait.comp，并回读结构特征。"""
    closest = (recipe.root or {}).get("closest") or ""
    expr = (f"(() => {{ const c = {control_expr}; if (!c || !c.closest) return null; "
            f"const root = c.closest({json.dumps(closest)}); if (!root) return null; "
            f"window.__ait.comp = root; return window.__ait.componentInfo(root); }})()")
    return await engine.ev(expr)


async def _click_point(engine, expr: str, what: str):
    box = await engine.ev(f"(() => {{ const el = {expr}; if (!el) return null; "
                          f"return window.__ait.rect(el); }})()")
    if not box:
        raise RecipeError(f"找不到{what}的位置（可能没渲染出来）")
    await engine._mouse(box["x"], box["y"])


async def _open(engine, spec):
    already = await engine.ev("""(() => {
      const c = window.__ait.comp;
      return c.getAttribute('aria-expanded') === 'true' || !!c.querySelector('[aria-expanded=true]');
    })()""")
    if already:
        return
    target = "input" if (isinstance(spec, dict) and spec.get("click") == "input") else "root"
    expr = ("window.__ait.componentInput(window.__ait.comp)" if target == "input"
            else "window.__ait.comp")
    await _click_point(engine, expr, "组件入口")
    # 浮层有入场动画：立刻算坐标会点到动画中途的位置，甚至点回遮罩把浮层关掉。
    await asyncio.sleep(0.35)


async def _type(engine, text: str):
    focused = await engine.ev("""(() => {
      const i = window.__ait.componentInput(window.__ait.comp);
      if (!i) return false;
      i.focus();
      if (i.select) i.select();
      return true;
    })()""")
    if not focused:
        raise RecipeError("组件里没有可输入的输入框")
    await engine.conn.call("Input.insertText", {"text": str(text)})
    await asyncio.sleep(0.15)


async def _pick(engine, text: str):
    """支持 "浙江/杭州" 这种多级路径：逐级点选，级联/树形都适用。"""
    segments = [part.strip() for part in str(text).split("/") if part.strip()]
    for segment in segments:
        await _pick_one(engine, segment)
        await asyncio.sleep(0.25)


async def _pick_one(engine, text: str):
    payload = json.dumps(str(text), ensure_ascii=False)
    found = await engine.ev(f"window.__ait.componentOption({payload})")
    for _ in range(5):
        if found.get("found"):
            break
        if not await engine.ev("window.__ait.componentScroll(1)"):
            break
        await asyncio.sleep(0.15)
        found = await engine.ev(f"window.__ait.componentOption({payload})")
    if not found.get("found"):
        hint = "、".join(found.get("names") or [])
        if found.get("ambiguous"):
            raise RecipeError(f"选项「{text}」命中 {found['ambiguous']} 个同名节点，无法确定点哪个")
        raise RecipeError(f"找不到选项「{text}」" + (f"；候选：{hint}" if hint else ""))
    if found.get("disabled"):
        raise RecipeError(f"选项「{text}」处于禁用状态")
    await engine._mouse(found["x"], found["y"])
    await asyncio.sleep(0.15)


POPPER_OPEN = ("(() => [...document.querySelectorAll('.el-popper, .ant-select-dropdown, .el-select-dropdown')]"
               ".some(node => node.offsetWidth > 0))()")


async def _expand(engine):
    """展开折叠的树节点：最多点 6 次，没有可展开的就当没这回事。"""
    for _ in range(6):
        if not await engine.ev(POPPER_OPEN):
            await _open(engine, True)
        boxes = await engine.ev("window.__ait.componentExpand()")
        if not boxes:
            return
        await engine._mouse(boxes[0]["x"], boxes[0]["y"])
        await asyncio.sleep(0.2)


async def _run_step(engine, step, values):
    if not isinstance(step, dict) or len(step) != 1:
        raise RecipeError(f"配方步骤格式不对：{step!r}")
    (name, arg), = step.items()
    if name not in STEPS:
        raise RecipeError(f"未知配方步骤：{name}")
    arg = _fill(arg, values)
    if name == "open":
        await _open(engine, arg)
    elif name == "type":
        await _type(engine, arg)
    elif name == "pick":
        await _pick(engine, arg)
    elif name == "press":
        await engine.press(arg)
        await asyncio.sleep(0.1)
    elif name == "wait":
        await asyncio.sleep(parse_wait_seconds(str(arg)))
    elif name == "close":
        await engine.press("Escape")
        await asyncio.sleep(0.25)   # 等浮层真正收起，否则下一步定位会暂时失效
    elif name == "expand":
        await _expand(engine)


async def _verify(engine, recipe, values):
    spec = _fill(recipe.verify or {}, values)
    if not spec:
        return True, ""
    if "js" in spec:
        result = await engine.ev(str(spec["js"]))
        return bool(result), "" if result else "verify.js 返回假值"
    current = await engine.ev("window.__ait.componentValue(window.__ait.comp)") or ""
    want = str(spec.get("value", spec.get("text", "")))
    # 级联路径 "浙江/杭州"：当前值通常带分隔符，只校验最后一级
    if "/" in want:
        want = [part for part in want.split("/") if part.strip()][-1]
    if want and _norm(want) not in _norm(current):
        return False, f"组件当前值「{current}」不含「{want}」"
    return True, ""


def _norm(text: str) -> str:
    return "".join(str(text).split())


async def run(engine, recipe, *, control_expr: str, option=None, value=None, label="") -> dict:
    """执行一份配方；成功返回证据，失败抛 RecipeError 交给调用方回退。"""
    # 上一操作留下的浮层会挡住后续控件的查找，先关掉再开始。
    if await engine.ev(POPPER_OPEN):
        await engine.press("Escape")
        await asyncio.sleep(0.15)
    info = await _pin_root(engine, recipe, control_expr)
    if not info:
        raise RecipeError("控件根没解析出来（closest 没命中）")
    values = {"option": option or "", "value": value if value is not None else (option or ""),
              "label": label or ""}
    for step in recipe.steps:
        await _run_step(engine, step, values)
    ok, detail = await _verify(engine, recipe, values)
    if not ok:
        raise RecipeError(detail or "校验没通过")
    current = await engine.ev("window.__ait.componentValue(window.__ait.comp)") or ""
    return {"ok": True, "recipe": recipe.name, "value": current, "steps": len(recipe.steps)}
