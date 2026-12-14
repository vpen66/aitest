"""将带来源的业务规则和可复用动作编译成普通场景 YAML。"""
from __future__ import annotations

import os
import re
import tempfile
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from . import scenario as sc
from .strategies import design


_GENERATED = "# 由 aitest generate 生成\n"
_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
_PARAM = re.compile(r"\{\{([a-zA-Z_][a-zA-Z_0-9]*)\}\}")


def _mapping(value, label):
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} 必须是字符串键的映射")
    return value


def _identifier(value, label):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{label} 必须使用小写字母、数字、下划线或连字符，并以字母或数字开头")
    return value


def _substitute(value, params):
    if isinstance(value, dict):
        return {key: _substitute(item, params) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, params) for item in value]
    if not isinstance(value, str):
        return value

    def lookup(match):
        key = match[1]
        if key not in params:
            raise ValueError(f"动作缺少参数 {key}")
        return params[key]

    if match := _PARAM.fullmatch(value):
        return lookup(match)
    return _PARAM.sub(lambda match: str(lookup(match)), value)


def _decimal(value):
    # 规则文件用字符串声明十进制精度，避免 YAML float 先丢精度。
    if type(value) is not int and not isinstance(value, str):
        raise ValueError("boundary 的 threshold 和 step 必须用十进制字符串或整数")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"无效的十进制数 {value!r}") from exc
    if not result.is_finite():
        raise ValueError("boundary 必须使用有限数值")
    return result


def _boundary_cases(value):
    cfg = _mapping(value, "boundary")
    parameter = cfg.get("param")
    if not isinstance(parameter, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", parameter):
        raise ValueError("boundary.param 必须是参数名")
    operator = cfg.get("operator")
    accepted = {">": {"above"}, ">=": {"at", "above"}, "<": {"below"}, "<=": {"below", "at"}}
    if not isinstance(operator, str) or operator not in accepted:
        raise ValueError("boundary.operator 需要 >、>=、< 或 <=")
    threshold, step = _decimal(cfg.get("threshold")), _decimal(cfg.get("step"))
    if step <= 0:
        raise ValueError("boundary.step 必须大于零")
    if not all(isinstance(cfg.get(key), dict) and cfg[key] for key in ("accept", "reject")):
        raise ValueError("boundary 必须明确提供 accept 与 reject 预期")
    with localcontext() as context:
        # 对齐两个操作数的十进制位并留出进位，避免 Decimal 默认精度吞掉边界差值。
        exponent = min(threshold.as_tuple().exponent, step.as_tuple().exponent)
        precision = max(threshold.adjusted(), step.adjusted()) - exponent + 3
        if precision > 1000 or abs(exponent) > 1000:
            raise ValueError("boundary 数值范围过大")
        context.prec = max(precision, 28)
        values = [("below", threshold - step), ("at", threshold), ("above", threshold + step)]
    cases = []
    for name, number in values:
        outcome = cfg["accept" if name in accepted[operator] else "reject"]
        cases.append({"id": name, "with": {**outcome, parameter: format(number, "f")}})
    return cases


def _compile_case(rule, case, actions):
    case_id = _identifier(case.get("id"), "case.id")
    action_name = case.get("use", rule.get("use"))
    if not isinstance(action_name, str) or action_name not in actions:
        raise ValueError(f"未登记的动作 {action_name!r}")
    action = _mapping(actions[action_name], f"动作 {action_name}")
    params = {**_mapping(rule.get("with", {}), "rule.with"),
              **_mapping(case.get("with", {}), "case.with")}
    data = _substitute(action, params)
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"动作 {action_name} 必须有 steps")
    has_assertion = False
    for step in steps:
        if isinstance(step, str) and step in sc.ACTION_KEYS and step not in {"api", "expect"}:
            continue
        if not isinstance(step, dict):
            raise ValueError(f"动作 {action_name} 存在无效步骤 {step!r}")
        commands = set(step) & (set(sc.ACTION_KEYS) - {"expect"})
        name, _ = sc.parse_step(step)
        standalone_expect = not commands and name == "expect"
        if not standalone_expect and (len(commands) != 1 or name not in commands):
            raise ValueError(f"动作 {action_name} 每步需要一个动作，行内 expect 写在动作之后")
        for key in ("expect", "wait_for"):
            if key in step:
                sc._condition_keys(step[key])
                has_assertion |= key == "expect"
        if name in ("verify_persistence", "layout"):
            has_assertion = True
        if name == "api":
            api = _mapping(step["api"], "api")
            if "expect_status" in api and type(api["expect_status"]) is not int:
                raise ValueError("api.expect_status 需要整数")
            has_assertion |= "expect_status" in api or bool(api.get("expect_body") or api.get("expect_json") or api.get("expect_schema"))
    if not has_assertion:
        raise ValueError(f"动作 {action_name} 必须至少包含一条断言")
    if "includes" in data:
        raise ValueError(f"动作 {action_name} 的 steps 必须自包含，请把前置步骤写在动作内")
    source = rule["source"].strip()
    data.update(name=f"{rule.get('name') or rule['id']} / {case_id}", source=source,
                covers=rule.get("covers", []))
    data["rule_id"] = rule["id"]
    for key in ("risk", "min_level", "depends_on", "resources", "role", "confirmed"):
        if key in rule:
            data[key] = rule[key]
    if why := sc.validate(data):
        raise ValueError(why)
    return case_id, data


def compile_plan(plan: dict) -> dict[str, dict]:
    plan = _mapping(plan, "规则文件")
    if type(plan.get("version")) is not int or plan["version"] != 1:
        raise ValueError("规则文件需要 version: 1")
    actions = _mapping(plan.get("actions"), "actions")
    rules = plan.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules 必须是非空列表")
    compiled = {}
    seen = set()
    for rule in rules:
        rule = _mapping(rule, "rule")
        rule_id = _identifier(rule.get("id"), "rule.id")
        if rule_id in seen:
            raise ValueError(f"重复的规则 {rule_id}")
        seen.add(rule_id)
        source = rule.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"规则 {rule_id} 需要 source（需求、契约或人工确认的来源）")
        covers = rule.get("covers", [])
        if not isinstance(covers, list) or any(not isinstance(path, str) or not path.strip() for path in covers):
            raise ValueError(f"规则 {rule_id} 的 covers 必须是路径模式列表")
        cases = rule.get("cases", [])
        if not isinstance(cases, list):
            raise ValueError(f"规则 {rule_id} 的 cases 必须是列表")
        cases = cases + list(design(rule))
        if "boundary" in rule:
            cases = cases + _boundary_cases(rule["boundary"])
        if not cases:
            cases = [{"id": "default"}]
        for case in cases:
            try:
                case_id, data = _compile_case(rule, _mapping(case, "case"), actions)
            except ValueError as exc:
                raise ValueError(f"规则 {rule_id}：{exc}") from exc
            filename = f"{rule_id}.{case_id}.yaml"
            if filename in compiled:
                raise ValueError(f"重复场景 {filename}")
            compiled[filename] = data
    return compiled


def generate(plan_path: Path, out_dir: Path) -> list[Path]:
    with plan_path.open(encoding="utf-8") as stream:
        compiled = compile_plan(sc.yaml.safe_load(stream))
    payloads = {out_dir / name: _GENERATED + sc.yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
                for name, data in compiled.items()}
    # 目录声明为一个生成套件。先检查冲突，避免旧例被误跑或覆盖手写文件。
    for path in sorted(out_dir.glob("*")):
        if path.name.startswith("_") or path.suffix not in (".yaml", ".yml"):
            continue
        if path not in payloads:
            raise ValueError(f"输出套件里有计划之外的场景 {path}，请选择空目录或整理旧文件")
        with path.open(encoding="utf-8") as stream:
            if stream.readline() != _GENERATED:
                raise ValueError(f"不会覆盖手写场景 {path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    for path, payload in payloads.items():
        stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=out_dir, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(payload)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return list(payloads)
