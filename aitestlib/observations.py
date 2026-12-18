"""只读条件检查与观测。"""
import asyncio
import time
from .contracts import check_json, check_schema, select_request, validate_network

from .scenario_spec import _norm_list


def check(engine, spec, dump, mark) -> list[str]:
    """返回失败原因列表；空列表=通过。"""
    fails: list[str] = []
    if isinstance(spec, str):
        spec = {"text": spec}

    for key, want in spec.items():
        if key == "columns":
            have = (dump.get("table") or {}).get("columns") or []
            missing = [c for c in _norm_list(want) if c not in have]
            if missing:
                fails.append(f"列缺失 {missing}（实际 {have[:8]}）")
        elif key == "layer_rows":
            have = ((dump.get("layer") or {}).get("table") or {}).get("rowCount", 0)
            if int(want) != have:
                fails.append(f"层内行数 {have} ≠ 期望 {want}")
        elif key == "rows":
            have = (dump.get("table") or {}).get("rowCount", 0)
            if int(want) != have:
                fails.append(f"行数 {have} ≠ 期望 {want}")
        elif key == "route":
            if str(want) not in (dump.get("route") or ""):
                fails.append(f"路由 {dump.get('route')} 不含 {want}")
        elif key == 'busy':
            if dump.get('busy') is not want:
                fails.append(f"加载状态 {dump.get('busy')} ≠ {want}")
        elif key == 'route_not':
            if not dump.get('route') or want in dump['route']:
                fails.append(f"路由 {dump.get('route')} 应不含 {want}")
        elif key == "origin":
            if want != dump.get("origin"):
                fails.append(f"站点 {dump.get('origin')} ≠ {want}")
        elif key == "layer":
            layer = dump.get("layer")
            title = layer.get("title", "") if isinstance(layer, dict) else (layer or "")
            if isinstance(want, bool):
                present = dump.get("layer_open", bool(layer))
                if present != want:
                    fails.append(f"弹层打开={present} ≠ {want}")
            elif str(want) not in title:
                fails.append(f"弹层标题「{title}」不含「{want}」")
        elif key == "text":
            if str(want) not in (dump.get("text") or ""):
                fails.append(f"页面文本不含「{want}」")
        elif key == "no_text":
            if str(want) in (dump.get("text") or ""):
                fails.append(f"页面文本仍含「{want}」")
        elif key in ("notification", "message", "error", "tooltip"):
            pool = dump.get(key + "s") or []
            for w in _norm_list(want):
                if not any(w in x for x in pool):
                    fails.append(f"{key} 里没有「{w}」（实际 {pool[:3]}）")
        elif key == "field":
            scope_fields = ((dump.get("layer") or {}).get("fields")
                            or (dump.get("form") or {}).get("fields") or [])
            for label, cond in (want or {}).items():
                fields = [f for f in scope_fields if f["label"] == label]
                if len(fields) != 1:
                    fails.append(f"字段「{label}」命中 {len(fields)} 个，期望 1 个")
                    continue
                f = fields[0]
                if isinstance(cond, dict):
                    for k, v in cond.items():
                        if k == "required" and bool(v) != bool(f.get("required")):
                            fails.append(f"字段「{label}」必填={f.get('required')} ≠ {v}")
                        elif k == "invalid" and f.get("invalid") is not v:
                            fails.append(f"字段「{label}」校验无效={f.get('invalid')} ≠ {v}")
                        elif k == "value" and str(v) != str(f.get("value")):
                            fails.append(f"字段「{label}」值 {f.get('value')!r} ≠ {v!r}")
                        elif k == "error" and str(v) not in (f.get("error") or ""):
                            fails.append(f"字段「{label}」报错 {f.get('error')!r} 不含 {v!r}")
                else:
                    if str(cond) != str(f.get("value")):
                        fails.append(f"字段「{label}」值 {f.get('value')!r} ≠ {cond!r}")
        elif key == "no_write":
            w = engine.writes_since(mark)
            if want and w:
                fails.append("出现了写请求：" + ", ".join(f"{x['method']} {x['url'][:60]}" for x in w))
        elif key == "write":
            w = engine.writes_since(mark)
            if not w:
                fails.append("期望有写请求，但没有")
            else:
                spec2 = want if isinstance(want, dict) else {}
                hit = w[-1]
                if spec2.get("method") and hit["method"] != spec2["method"].upper():
                    fails.append(f"写请求方法 {hit['method']} ≠ {spec2['method']}")
                if spec2.get("path") and spec2["path"] not in hit["url"]:
                    fails.append(f"写请求路径不含 {spec2['path']}")
                if spec2.get("status") is not None and hit.get("status") != spec2["status"]:
                    fails.append(f"写请求状态 {hit.get('status')} ≠ {spec2['status']}")
        elif key in ("request", "response"):
            spec2 = want if isinstance(want, dict) else {}
            hit, problems = select_request(engine, spec2, mark)
            fails.extend(problems)
            if not hit:
                continue
            if key == "response" and hit.get("network_error"):
                fails.append(f"请求失败：{hit['network_error']}")
            elif key == "response" and not hit.get("finished"):
                fails.append(f"等待响应完成：{spec2.get('path', '')}")
            if spec2.get("status") is not None and hit.get("status") != spec2["status"]:
                fails.append(f"状态 {hit.get('status')} ≠ {spec2['status']}")
            for option, field in (("json", "resp"), ("body_json", "post")):
                if option in spec2:
                    if hit.get(field + "_truncated"):
                        fails.append("请求或响应超出采集长度，无法验证完整 JSON")
                    else:
                        fails.extend(check_json(hit.get(field), spec2[option]))
            if "schema" in spec2:
                if hit.get("resp_truncated"):
                    fails.append("响应不完整，无法验证 JSON Schema")
                else:
                    fails.extend(check_schema(hit.get("resp"), spec2["schema"]))
            if spec2.get("body_ready") and hit.get("resp") in (None, "<unavailable>"):
                fails.append("等待可读取的响应体")
            if spec2.get("response_contains") and spec2["response_contains"] not in (hit.get("resp") or ""):
                fails.append(f"响应体不含「{spec2['response_contains']}」")
        else:
            fails.append(f"未知断言 {key}")
    return fails



_NETWORK_CHECKS = {"request", "response", "write", "no_write"}
_LIGHT_CHECKS = {"route", "route_not", "busy", "layer", "notification", "message", "error", "origin", "tooltip"}
_CONTROL_CHECKS = {"checkbox", "radio", "switch", "table", "tree_check"}
_CHECKS = _NETWORK_CHECKS | _LIGHT_CHECKS | _CONTROL_CHECKS | {"rows", "columns", "layer_rows", "field", "text",
                                                               "no_text"}


def _choice_expected(kind: str, spec: dict) -> bool:
    keys = {"label", "selector", "scope", "option" if kind == "radio" else "checked"}
    if not isinstance(spec, dict) or spec.keys() - keys:
        raise ValueError(f"无效的 {kind} 配置")
    for key in spec.keys() - {"checked"}:
        if not isinstance(spec[key], str) or not spec[key].strip():
            raise ValueError(f"{kind}.{key} 需要非空文本")
    if kind == "radio":
        if "option" not in spec:
            raise ValueError("radio 需要 option，可附加 label 或 selector 限定组")
        return True
    if not (spec.get("label") or spec.get("selector")) or type(spec.get("checked")) is not bool:
        raise ValueError("switch 需要 label 或 selector，以及布尔 checked")
    return spec["checked"]


def _validate_table_check(spec):
    if (not isinstance(spec, dict) or spec.keys() - {"query", "scope", "selector", "rows", "matches", "order"}
            or not ({"rows", "matches", "order"} & spec.keys())):
        raise ValueError("table 条件需要 rows、matches 或 order，可附加 query、scope、selector")
    if 'order' in spec:
        order = spec['order']
        if (not isinstance(order,list) or not 2<=len(order)<=50 or
                any(not isinstance(v,str) or not v.strip() for v in order) or len(set(order))!=len(order)):
            raise ValueError('table.order 需要 2–50 个唯一的单元格文本')
    for key in spec.keys() & {"rows", "matches"}:
        if type(spec[key]) is not int or spec[key] < 0:
            raise ValueError(f"table.{key} 需要非负整数")


def validate_tree(spec, *, action=False):
    if (not isinstance(spec,dict) or spec.keys()-{'path','checked','scope'} or
            not isinstance(spec.get('path'),list) or not spec['path'] or
            any(not isinstance(v,str) or not v.strip() for v in [spec.get('scope','default'),*spec['path']]) or
            (type(spec.get('checked')) is not bool and (action or spec.get('checked')!='mixed'))):
        raise ValueError('tree_check 需要非空 path 数组和布尔 checked，断言时还可用 mixed')


async def _control_failures(engine, kind: str, spec, read_only: bool = True) -> list[str]:
    if kind=='tree_check':
        state = await engine.tree_check(**spec,read_only=True)
        return [] if state['count']==1 and state['checked']==spec['checked'] else [f'树节点状态不符 {state}']
    if kind == "checkbox":
        return await _checkbox_failures(engine, spec, read_only=read_only)
    if kind == "table":
        query = {key: spec[key] for key in ("query", "scope", "selector") if key in spec}
        result = await engine.table(**query, limit=50 if 'order' in spec else 0)
        if result["count"] != 1:
            return [f"命中 {result['count']} 张表，期望 1 张，可指定 selector"]
        if 'order' in spec:
            positions = []
            if result['matched']>len(result['rows']):
                return ['排序验证范围超出 50 行，请缩小范围']
            for text in spec['order']:
                hits = [i for i,row in enumerate(result['rows']) if text in row]
                if len(hits)!=1:
                    return [f'排序目标 {text} 命中 {len(hits)} 行']
                positions.extend(hits)
            if positions!=sorted(set(positions)):
                return [f'行顺序不符，实际位置 {positions}']
        return [f"表格 {key}={result[field]} ≠ {spec[key]}" for key, field in (("rows", "rowCount"), ("matches", "matched"))
                if key in spec and spec[key] != result[field]]
    expected = _choice_expected(kind, spec)
    state = await engine.choice(kind, spec, read_only=read_only)
    if state["count"] != 1:
        return [f"{kind} 命中 {state['count']} 个，期望 1 个"]
    if state["checked"] != expected:
        return [f"{kind} 状态不符，期望 checked={expected}"]
    return []


def checkbox_specs(spec):
    items = spec if isinstance(spec, list) else [spec]
    if not items:
        raise ValueError("checkbox 至少需要一个控件")
    for item in items:
        if (not isinstance(item, dict) or type(item.get("checked")) is not bool
                or item.get("scope", "layer") not in ("layer", "page")
                or item.keys() - {"selector", "checked", "scope", "group", "row", "column"}):
            raise ValueError("checkbox 需要布尔 checked，scope 可选 layer 或 page")
        keys = item.keys() & {"selector", "group", "row", "column"}
        if not all(isinstance(item[k], str) and item[k].strip() for k in keys) or keys not in (
                {"selector"}, {"row", "column"}, {"group", "row", "column"}):
            raise ValueError("checkbox 需要 selector 或 row + column（可带 group）")
    return items


async def _checkbox_failures(engine, spec, read_only: bool) -> list[str]:
    fails = []
    for item in checkbox_specs(spec):
        state = await engine.checkbox(**item, read_only=read_only)
        label = item.get("selector") or " / ".join(item[k] for k in ("group", "row", "column") if k in item)
        if state["count"] != 1:
            fails.append(f"复选框 {label} 命中 {state['count']} 个，期望 1 个")
        elif state.get('mixed') or state["checked"] != item["checked"]:
            fails.append(f"复选框 {label} 状态不符，期望 checked={item['checked']}")
    return fails


def _condition_keys(spec) -> set[str]:
    if isinstance(spec, str) and spec:
        return {"text"}
    if not isinstance(spec, dict) or not spec:
        raise ValueError("条件需要一个非空对象或可见文本")
    if unknown := spec.keys() - _CHECKS:
        hint = ''
        if 'timeout' in unknown:
            hint += '；timeout 是动作顶层字段，不是 wait_for/expect 条件'
        if 'dialog' in unknown:
            hint += '；确认或弹层预期用 expect_dialog:{"title":"..."}，不是 wait_for.dialog'
        raise ValueError(f"未知条件：{', '.join(sorted(unknown))}。可用条件 {', '.join(sorted(_CHECKS))}{hint}")
    if 'checkbox' in spec:
        checkbox_specs(spec['checkbox'])
    if 'tree_check' in spec:
        validate_tree(spec['tree_check'])
    if 'busy' in spec and type(spec['busy']) is not bool:
        raise ValueError('busy 需要布尔值')
    if 'route_not' in spec and (not isinstance(spec['route_not'], str) or not spec['route_not'].strip()):
        raise ValueError('route_not 需要非空路由文本')
    for key in ("response", "request"):
        if key not in spec:
            continue
        validate_network(key, spec[key])
    if "field" in spec:
        fields = spec["field"]
        if not isinstance(fields, dict) or not fields:
            raise ValueError("field 需要至少一个字段条件")
        for cond in fields.values():
            if isinstance(cond, dict):
                if not cond or cond.keys() - {"required", "error", "value", "invalid"}:
                    raise ValueError("field 支持 required、error、value 和 invalid 条件")
                if "invalid" in cond and type(cond["invalid"]) is not bool:
                    raise ValueError("field.invalid 需要布尔值")
    if "no_write" in spec and not isinstance(spec["no_write"], bool):
        raise ValueError("no_write 必须为布尔值")
    for key in spec.keys() & {"radio", "switch"}:
        _choice_expected(key, spec[key])
    if "table" in spec:
        _validate_table_check(spec["table"])
    return set(spec)


async def observe(engine, spec, mark: int, timeout: float = 0) -> tuple[dict, list[str]]:
    """立即检查，只轮询观测。超时预算包含回读耗时，不重发动作。"""
    keys = _condition_keys(spec)
    control_keys = keys & _CONTROL_CHECKS
    snapshot_keys = keys - control_keys
    snapshot_spec = {key: val for key, val in spec.items() if key in snapshot_keys} if control_keys else spec
    deadline = time.monotonic() + timeout
    snapshot, fails = {}, []
    absence = "no_write" in keys and spec["no_write"] is True
    # 请求数量和唯一性需要观察完整窗口，以发现延迟的重复提交。
    counted = {k: spec[k] for k in keys & {"request", "response"}
               if "count" in spec[k] or spec[k].get("match") == "unique"}
    observed = False
    while True:
        remaining = deadline - time.monotonic()
        if timeout and remaining <= 0 and observed:
            if absence and engine.writes_since(mark):
                return snapshot, check(engine, {"no_write": True}, {}, mark)
            if counted and snapshot_keys <= _NETWORK_CHECKS:
                return snapshot, check(engine, snapshot_spec, snapshot, mark)
            if counted:
                fails.extend(problem for problem in check(engine, counted, {}, mark) if problem not in fails)
            return snapshot, fails
        if timeout and remaining <= 0:
            return snapshot, fails or ["观测到达时间上限"]
        try:
            if not snapshot_keys <= _NETWORK_CHECKS:
                light = snapshot_keys <= (_LIGHT_CHECKS | _NETWORK_CHECKS)
                read = engine.state() if light else engine.dump()
                snapshot = await asyncio.wait_for(read, remaining) if timeout else await read
                if 'busy' in snapshot_keys and 'busy' not in snapshot:
                    snapshot['busy'] = (await engine.live_sync())['busy']
            fails = check(engine, snapshot_spec, snapshot, mark)
            for key in sorted(control_keys):
                read = _control_failures(engine, key, spec[key])
                remaining = max(0, deadline - time.monotonic())
                fails.extend(await asyncio.wait_for(read, remaining) if timeout else await read)
        except asyncio.TimeoutError:
            return snapshot, fails or ["CDP 回读超时"]
        if fails and any(f.startswith("请求失败：") for f in fails):
            return snapshot, fails
        remaining = deadline - time.monotonic()
        observed = True
        if not timeout or remaining <= 0 or (not fails and not absence and not counted):
            return snapshot, fails
        if absence and engine.writes_since(mark):
            return snapshot, fails or check(engine, {"no_write": True}, {}, mark)
        if not fails and (absence or counted):
            # 页面已达标，剩余预算仅监视网络，避免重复全页回读。
            snapshot_spec = {**counted, **({"no_write": True} if absence else {})}
            snapshot_keys = set(snapshot_spec)
            control_keys = set()
        if hasattr(engine, "wait_change"):
            await engine.wait_change(min(remaining, 0.25 if engine.conn else 0.075))
        else:
            await asyncio.sleep(min(0.075, remaining))
