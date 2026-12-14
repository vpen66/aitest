"""场景加载、参数与分块。"""
import os
import re

import yaml


CONTROL_ACTIONS = ("radio", "switch", "hover", "press", "paginate")
ACTION_KEYS = ("goto", "click", "open", "fill", "select", "filter", "submit", "cancel",
               "esc", "wait", "shot", "api", "dump", "expect", "upload", "pause", "checkbox", "reload", "js",
               "component", "verify_persistence", "layout") + CONTROL_ACTIONS
_PARAM_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


def parameter_names(scenario: dict) -> list[str]:
    names = scenario.get("parameters", [])
    if (not isinstance(names, list) or any(not isinstance(n, str) or not _PARAM_NAME.fullmatch(n) for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("parameters 必须是互不重复的变量名列表")
    return names


def bind_parameters(scenario: dict, values: dict | None = None) -> dict:
    names = parameter_names(scenario)
    values = {} if values is None else values
    if not isinstance(values, dict) or not all(isinstance(key, str) for key in values):
        raise ValueError("params 必须是变量名到值的映射")
    if unknown := values.keys() - set(names):
        raise ValueError(f"未声明的场景参数：{', '.join(sorted(unknown))}")
    variables = {**(scenario.get("vars") or {}), **values}
    if missing := [name for name in names if variables.get(name) is None or variables[name] == ""]:
        raise ValueError(f"缺少场景参数：{', '.join(missing)}")
    return {**scenario, "vars": variables} if values else scenario


def parse_step(step):
    """步骤字典里可能有 rollback/expect 等修饰键，取第一个真正是动作的键。"""
    if isinstance(step, str):
        return step, None
    if not isinstance(step, dict):
        return "dump", None
    for k in step:
        if k in ACTION_KEYS:
            return k, step[k]
    return "dump", None


def _field_args(arg, value_key: str = "value"):
    """填/选字段的入参：`{标签: 值}` 或行级 `{row: 行内文字, value/option: 值}`。"""
    if isinstance(arg, dict) and "row" in arg:
        yield (str(arg.get("label") or ""), str(arg.get(value_key, "")), str(arg["row"]))
        return
    for k, v in (arg or {}).items():
        if isinstance(v, dict):
            yield (str(k), str(v.get(value_key, "")), v.get("row"))
        else:
            yield (str(k), str(v), None)


def load(path: str) -> dict:
    """读场景；`includes` 在这里递归展开成前置步骤（相对场景文件所在目录）。"""
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return _expand(data, path, ())


def _expand(data: dict, path: str, chain: tuple[str, ...]) -> dict:
    """把 includes 展开成步骤前缀；循环引用直接报错，不静默截断。"""
    if not isinstance(data, dict):
        raise ValueError(f"场景文件需要 YAML 映射：{path}")
    here = os.path.dirname(os.path.abspath(path))
    chain = chain + (os.path.abspath(path),)
    steps: list = []
    for inc in data.get("includes") or []:
        inc_path = str(inc)
        if not os.path.isabs(inc_path):
            inc_path = os.path.join(here, inc_path)
        inc_path = os.path.abspath(inc_path)
        if inc_path in chain:
            raise ValueError(f"includes 循环引用：{' → '.join(chain + (inc_path,))}")
        with open(inc_path, encoding="utf-8") as f:
            sub = yaml.safe_load(f) or {}
        sub = _expand(sub, inc_path, chain)
        steps.extend(sub.get("steps") or [])
        data["mutates"] = bool(data.get("mutates") or sub.get("mutates"))
        if param_names := parameter_names(sub):
            data["parameters"] = list(dict.fromkeys(parameter_names(data) + param_names))
        if sub.get("cleanup"):
            data["cleanup"] = list(data.get("cleanup") or []) + list(sub["cleanup"])
    data["steps"] = steps + list(data.get("steps") or [])
    return data


def tag_blocks(steps: list) -> list[tuple[str | None, dict]]:
    """`tag:` 开启一个块，其后未标 tag 的步骤都归它；块外（第一个 tag 前）永远执行。"""
    out, cur = [], None
    for st in steps:
        if isinstance(st, dict) and st.get("tag") is not None:
            cur = str(st["tag"]).strip() or None
        out.append((cur, st))
    return out


def select_steps(steps: list, only: list[str] | None) -> tuple[list[tuple[int, dict]], int]:
    """按 `--only` 选块，返回 (原始序号, 步骤) 与跳过数；序号保持原样，便于定位。"""
    picked: list[tuple[int, dict]] = []
    skipped = 0
    want = {t.strip() for t in (only or []) if str(t).strip()}
    if not want:
        return [(i, st) for i, (_, st) in enumerate(tag_blocks(steps), 1)
                if not _is_marker(st)], 0
    blocks = tag_blocks(steps)
    if missing := want - {tag for tag, _ in blocks}:
        raise ValueError(f"不存在的 tag：{'、'.join(sorted(missing))}")
    for i, (tag, st) in enumerate(blocks, 1):
        if _is_marker(st):
            continue
        if tag is None or tag in want:
            picked.append((i, st))
        else:
            skipped += 1
    return picked, skipped


def _is_marker(step) -> bool:
    """只写了 `- tag: 名字` 的占位步骤：切换块标记，本身不是一个动作。"""
    return (isinstance(step, dict) and "tag" in step
            and not any(k in ACTION_KEYS for k in step))


def _norm_list(v):
    return [str(x).strip() for x in v] if isinstance(v, list) else [str(v).strip()]


def _ignored_write(write: dict, patterns) -> bool:
    """`ignore_writes` 用来声明埋点/统计这类不需要回滚的请求。"""
    if not patterns:
        return False
    for pattern in patterns:
        if not isinstance(pattern, dict):
            continue
        if pattern.get("method") and write.get("method") != str(pattern["method"]).upper():
            continue
        if pattern.get("path_contains") and str(pattern["path_contains"]) not in write.get("url", ""):
            continue
        return True
    return False
