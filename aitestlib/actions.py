"""浏览器动作与清理步骤。"""
from __future__ import annotations

import asyncio
import json
import math
import time

from .contracts import check_api, validate_json, schema_validator
from .engine import QUERY_NAMES
from .duration import parse_wait_seconds
from .observations import _condition_keys, _control_failures, observe
from .scenario_spec import ACTION_KEYS, CONTROL_ACTIONS, _field_args, parse_step
from .mcp_policy import current, PolicyError


def validate(scenario: dict, allow_irreversible: bool = False) -> str | None:
    """写场景必须能回滚：要么每步带 rollback，要么场景带 cleanup。"""
    if policy := current.get():
        policy.scenario(scenario)
    steps = scenario.get("steps")
    if not isinstance(steps, list) or not steps:
        return "场景需要非空 steps"
    cleanup = scenario.get("cleanup")
    for ignored in scenario.get("ignore_writes") or []:
        if (not isinstance(ignored, dict) or ignored.keys() - {"method", "path_contains"}
                or not isinstance(ignored.get("path_contains"), str) or not ignored["path_contains"].strip()):
            return "ignore_writes 需要具体的 path_contains，不能忽略所有写请求"
    if "verify_cleanup" in scenario:
        if not cleanup:
            return "verify_cleanup 需要 cleanup"
        readback_spec(scenario["verify_cleanup"])
    guarded = False
    for i, step in enumerate(steps, 1):
        name, arg = parse_step(step)
        opts = step if isinstance(step, dict) else {}
        if name not in ACTION_KEYS or (name == "dump" and name not in opts and step != "dump" and "tag" not in opts):
            return f"第 {i} 步动作无效"
        if len(opts.keys() & (set(ACTION_KEYS) - {"expect"})) > 1 or (name == "expect" and opts.keys() & (set(ACTION_KEYS) - {"expect"})):
            return f"第 {i} 步必须只有一个动作，行内 expect 应写在动作之后"
        if name == "api" and (not isinstance(arg, dict) or not arg.get("path")):
            return f"第 {i} 步 api 需要 path"
        if name == "api" and "expect_schema" in arg:
            schema_validator(arg["expect_schema"])
        if name == "api" and "expect_json" in arg:
            validate_json(arg["expect_json"])
        if name == "verify_persistence":
            readback_spec(arg)
        if "on_failure_verify" in opts:
            readback_spec(opts["on_failure_verify"])
        rb = opts.get("rollback")
        if "rollback" in opts and not valid_recovery(rb if isinstance(rb, list) else [rb]):
            return f"第 {i} 步 rollback 无效"
        guarded |= bool(rb)
        write_api = name == "api" and isinstance(arg, dict) and str(arg.get("method", "GET")).upper() not in ("GET", "HEAD", "OPTIONS")
        if write_api and not (scenario.get("mutates") or allow_irreversible):
            return f"第 {i} 步写 API 需要 mutates: true 与清理方案"
        if not allow_irreversible and not (cleanup or rb) and (
                opts.get("mutates") or (scenario.get("mutates") and (write_api or name in ("submit", "upload")))):
            return f"第 {i} 步缺少 rollback / cleanup"
    if "cleanup" in scenario and not valid_recovery(cleanup, require_action=bool(scenario.get("mutates"))):
        return "cleanup 需要非空有效步骤"
    if scenario.get("mutates") and not (allow_irreversible or guarded or cleanup):
        return "mutates: true 但没有 step.rollback 也没有 cleanup —— 拒绝执行。"
    return None


def valid_recovery(steps, *, require_action=True):
    if not isinstance(steps, list) or not steps:
        return False
    restoring = False
    for step in steps:
        name, arg = parse_step(step)
        if name in BROWSER_ACTIONS - {"open", "goto", "hover", "reload"}:
            restoring = True
        if name not in BROWSER_ACTIONS | {"api", "expect", "wait"}:
            return False
        if name == "api":
            if not isinstance(arg, dict) or not arg.get("path"):
                return False
            if str(arg.get("method", "GET")).upper() not in ("GET", "HEAD", "OPTIONS"):
                restoring = True
            if "expect_schema" in arg:
                schema_validator(arg["expect_schema"])
            if "expect_json" in arg:
                validate_json(arg["expect_json"])
        if isinstance(step, dict):
            for key in ("wait_for", "expect"):
                if key in step:
                    _condition_keys(step[key])
    return restoring or not require_action


async def _run_sub(engine, steps, label: str) -> list[str]:
    """执行回滚/清理步骤。守卫失败后停止，避免对错误记录执行后续操作。"""
    fails = []
    for st in steps or []:
        name, arg = parse_step(st)
        mark = engine.mark()
        options = st if isinstance(st, dict) else {}
        condition = options.get("wait_for")
        expect = arg if name == "expect" else options.get("expect")
        try:
            timeout = float(options.get("timeout", 3))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout 必须为有限正数（秒）")
            for spec in (condition, expect):
                if spec is not None:
                    _condition_keys(spec)
            if name == "api":
                spec = arg if isinstance(arg, dict) else {}
                res = await engine.api(spec.get("method", "GET"), spec.get("path", ""),
                                       spec.get("body"), spec.get("base"))
                if problems := check_api(spec, res, cleanup=True):
                    raise ValueError("；".join(problems))
            elif name in BROWSER_ACTIONS:
                await execute_action(engine, name, arg, conditioned=bool(condition) or name == "open")
            elif name == "wait":
                await asyncio.sleep(parse_wait_seconds(arg))
            elif name != "expect":
                raise ValueError(f"不支持的 {label} 动作 {name}")
            for spec in (condition, expect):
                if spec is not None:
                    _, problems = await observe(engine, spec, mark, timeout)
                    if problems:
                        raise RuntimeError("；".join(problems))
        except Exception as e:
            fails.append(f"{label} {name}: {str(e)[:160]}")
            break
    return fails


async def _await_feedback(engine, timeout: float = 1.5) -> dict:
    """提交后等"提示语/行内报错"出现（最多 timeout 秒），避免固定 sleep 的抖动。"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            state = await engine.state()
            if any(state.get(k) for k in ('errors', 'notifications', 'messages')):
                break
        except RuntimeError:
            pass  # 导航时上下文短暂失效
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await engine.wait_change(min(remaining, .25))
    return await engine.dump()


BROWSER_ACTIONS = {"goto", "click", "open", "fill", "select", "filter", "submit", "cancel", "esc", "upload", "js",
                   "component"}
BROWSER_ACTIONS.update({"checkbox", "reload", *CONTROL_ACTIONS})


async def execute_action(engine, name: str, arg=None, *, conditioned: bool = False):
    if name in ("checkbox", "radio", "switch"):
        if fails := await _control_failures(engine, name, arg, read_only=False):
            raise RuntimeError("；".join(fails))
        return None
    if name == "press":
        return await engine.press(arg)
    if name == "paginate":
        spec = arg if isinstance(arg, dict) else {"target": arg}
        return await engine.paginate(**spec)
    if name == "reload":
        if not conditioned:
            raise ValueError("reload 需要 wait_for 就绪条件")
        return await engine.reload()
    if name == "goto":
        return await engine.goto(str(arg), settle=0, reload=False) if conditioned else await engine.goto(str(arg))
    if name == "js":
        if (policy := current.get()) and not policy.js:
            raise PolicyError(policy.instructions)
        return await engine.ev(str(arg))
    if name == "component":
        spec = arg if isinstance(arg, dict) else {}
        if not spec.get("kind") or not spec.get("label"):
            raise ValueError("component 需要 {kind, label, value}")
        return await engine.component(str(spec["kind"]), str(spec["label"]), str(spec.get("value", "")),
                                      row=spec.get("row"), selector=spec.get("selector"),
                                      context=spec.get("context"), scope=spec.get("scope"))
    if name in ("click", "hover"):
        spec = arg if isinstance(arg, dict) else {"text": arg}
        opts = {"role": spec.get("role"), "scope": spec.get("scope"),
                "exact": spec.get("exact", True), "row": spec.get("row")}
        if spec.get("strict", bool(spec.get("role") or spec.get("row"))):
            opts["strict"] = True
        for key in ("selector", "context", "row_exact", "first", "candidate_id"):
            if key in spec:
                opts[key] = spec[key]
        if spec.get("selector") or spec.get("context"):
            opts.setdefault("strict", True)
        if name == "hover":
            opts["hover"] = True
        if "required" in spec:
            # required: false = "有就点，没有就跳过"，用于响应式/AB 站点里时有时无的入口。
            opts["required"] = bool(spec["required"])
        if "ready_timeout" in spec:
            ready_timeout = float(spec["ready_timeout"])
            if not math.isfinite(ready_timeout) or ready_timeout <= 0:
                raise ValueError("ready_timeout 必须为有限正数（秒）")
            opts["ready_timeout"] = ready_timeout
        text = spec.get("text", "")
        if not text:
            if not (spec.get("selector") or spec.get("context") or spec.get("candidate_id")):
                raise ValueError("click 需要 text、selector、context 或 candidate_id 限定目标")
            opts["exact"] = False
        return await engine.click(text, **opts)
    if name == "open":
        result = await engine.open_row(arg["row"], arg["action"])
        if not conditioned and not await engine.wait_layer():
            raise RuntimeError("点击后未出现抽屉或弹窗；若动作会跳转页面，请用 wait_for.route")
        return result
    if name in ("fill", "select"):
        # 多字段属于同一意图，依次操作以支持联动和原生键盘事件。
        for label, value, row in _field_args(arg, value_key="option" if name == "select" else "value"):
            params = arg if "row" in arg else arg.get(label)
            params = params if isinstance(params, dict) else {}
            locator = {key: params[key] for key in ("selector", "context", "scope") if key in params}
            if name == "select":
                if params.get("search") is not None:
                    locator["search"] = str(params["search"])
                await engine.select(label, value, row=row, **locator)
            else:
                result = await engine.fill(label, value, row=row, **locator)
                if result.get("matched") is False:
                    raise RuntimeError(f"字段「{label or row}」回读值与输入不一致")
        return None
    if name == "filter":
        spec = arg or {}
        explicit = "fields" in spec and isinstance(spec["fields"], dict)
        fields = spec["fields"] if explicit else spec
        await engine.ensure()
        for label, value in fields.items():
            kind = await engine.ev(
                f"""(() => {{ const f = window.__ait.field({json.dumps(str(label), ensure_ascii=False)});
                return f?.control?.closest('select, [role=combobox], .ant-select, .el-select') ? 'select' : 'fill'; }})()"""
            )
            await execute_action(engine, kind, {label: value})
        result = None
        if explicit:
            if spec.get("apply") is not None:
                apply = spec["apply"]
                apply = {"text": apply} if isinstance(apply, str) else dict(apply)
                apply.setdefault("strict", True)
                result = await execute_action(engine, "click", apply)
        else:
            # Compatibility with existing flat filter scenarios.
            result = await engine._click_any(QUERY_NAMES, scope=None)
            if result.get("err"):
                raise RuntimeError("找不到旧版 filter 的查询按钮，请在 filter.apply 指定实际控件")
        if not conditioned:
            await engine.wait_idle(3.0, 0.35)
        return result
    if name == "submit":
        result = await execute_action(engine, "click", arg) if arg else await engine.submit()
        if not conditioned:
            await engine.wait_idle(3.0, 0.4)
        return result
    if name == "cancel":
        return await execute_action(engine, "click", arg) if arg else await engine.cancel()
    if name == "esc":
        return await engine.press("Escape")
    if name == "upload":
        if ("image" in arg) == ("file" in arg):
            raise ValueError("upload 须在 file 与 image 中二选一")
        label, selector = arg["label"], arg.get("selector")
        if "image" in arg:
            from .fixtures import fixture_image

            if not isinstance(arg["image"], dict):
                raise ValueError("upload.image 须为对象，例如 {format: jpg, width: 800, height: 600}")
            path = fixture_image(**arg["image"])["path"]
        else:
            path = arg["file"]
        return await engine.upload(label, path, selector=selector)
    raise ValueError(f"未知浏览器动作 {name}")


def readback_spec(spec):
    """读回只发一次 GET，必须验证具体业务字段或明确的删除状态。"""
    if not isinstance(spec, dict) or not isinstance(spec.get('path'), str) or not spec['path'].startswith('/'):
        raise ValueError('读回需要站内 path')
    if spec.keys() - {'path', 'base', 'expect_status', 'expect_json'}:
        raise ValueError('读回只支持 GET path/base/expect_status/expect_json')
    if 'expect_json' in spec:
        validate_json(spec['expect_json'])
    elif spec.get('expect_status') not in (404, 410):
        raise ValueError('读回需要 expect_json 或删除后的 404/410')
    return spec


async def readback(engine, spec):
    readback_spec(spec)
    result = await engine.api('GET', spec['path'], None, spec.get('base'))
    return {'status': result['status'], 'fails': check_api(spec, result, cleanup=True)}
