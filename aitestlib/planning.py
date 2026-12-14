"""把可信规则、状态图和待确认测试点编成有依赖的执行计划。"""

from pathlib import Path
import re

from . import rules, scenario as sc
from .diagnostics import level
from .strategies import candidates, state_paths


def build(plan):
    if not isinstance(plan, dict) or plan.get("version", 1) != 1:
        raise ValueError("需要 version: 1 的计划")
    if not isinstance(plan.get("scenarios", {}), dict) or not isinstance(plan.get("pending", []), list):
        raise ValueError("scenarios 需要场景映射，pending 需要列表")
    if "budget_seconds" in plan and (type(plan["budget_seconds"]) is not int or plan["budget_seconds"] < 1):
        raise ValueError("budget_seconds 需要正整数")
    cases = {}
    pending = list(plan.get("pending", []))
    if plan.get("operations"):
        pending.extend(
            candidates(
                plan.get("feature", ""), plan["operations"], plan.get("strategies"), plan.get("fields", [])
            )
        )
    if plan.get("rules"):
        approved = []
        for rule in plan["rules"]:
            if rule.get("confirmed") is False or rule.get("source") in ("auto", "probe", "observation"):
                pending.append({"name": rule.get("name", rule["id"]), "risk": rule.get("risk", "normal")})
            else:
                approved.append(rule)
        if approved:
            cases.update(
                {
                    Path(k).stem: v
                    for k, v in rules.compile_plan({**plan, "rules": approved, "version": 1}).items()
                }
            )
    for name, data in plan.get("scenarios", {}).items():
        if name in cases:
            raise ValueError(f"重复场景 {name}")
        if not isinstance(data, dict):
            raise ValueError(f"{name} 需要场景对象")
        if data.get("confirmed") is False:
            pending.append({"name": data.get("name", name), "risk": data.get("risk", "normal")})
            continue
        cases[name] = data
    graph = plan.get("graph")
    if graph:
        paths = state_paths(graph)
        for edge in graph["transitions"]:
            key = "edge-" + edge["id"]
            if key in cases:
                raise ValueError(f"重复状态转换 {key}")
            if edge["id"] not in paths:
                pending.append({"name": key + " 不可达或超出探索预算", "risk": edge.get("risk", "normal")})
                continue
            steps = list(graph.get("setup", []))
            for part in paths[edge["id"]]:
                if not part.get("expect") or not part.get("steps"):
                    raise ValueError(f"转换 {part['id']} 需要 steps 和 expect")
                steps.extend(part["steps"])
                steps.append({"expect": part["expect"]})
            cases[key] = {
                **graph.get("defaults", {}),
                "steps": steps,
                "source": graph["source"],
                "risk": edge.get("risk", "normal"),
                "transitions": [p["id"] for p in paths[edge["id"]]],
            }
    for key, data in cases.items():
        if not isinstance(key, str) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", key):
            raise ValueError(f"无效场景标识 {key}")
        if not isinstance(data, dict) or not isinstance(data.get("source"), str) or not data["source"].strip():
            raise ValueError(f"{key} 需要 source")
        if any(type(data.get(flag, False)) is not bool for flag in ("confirmed", "parallel", "mutates")):
            raise ValueError(f"{key} 的 confirmed、parallel 和 mutates 必须是布尔值")
        if not isinstance(data.get("name", key), str) or key in ("quality", "defects"):
            raise ValueError(f"{key} 需要文本名称，场景标识不能占用 quality 或 defects")
        if data.get("includes") or data.get("parameters"):
            raise ValueError(f"{key} 请展开 includes 和 parameters 后再执行计划")
        if why := sc.validate(data):
            raise ValueError(f"{key}：{why}")
        if not any(level(st) for st in data["steps"]):
            raise ValueError(f"{key} 缺少结果断言，wait_for 仅表示就绪")
        if type(data.get("min_level", 1)) is not int or not 1 <= data.get("min_level", 1) <= 5:
            raise ValueError("min_level 需要 1–5")
        for field in ("depends_on", "resources"):
            if not isinstance(data.get(field, []), list) or any(
                not isinstance(x, str) or not x for x in data.get(field, [])
            ):
                raise ValueError(f"{key}.{field} 需要非空字符串列表")
        for st in data["steps"]:
            action, arg = sc.parse_step(st)
            if (
                action == "api"
                and arg.get("method", "GET").upper() not in ("GET", "HEAD", "OPTIONS")
                and not data.get("mutates")
            ):
                raise ValueError(f"{key} 写 API 需要 mutates 和清理方案")
            if action == "pause":
                raise ValueError(f"{key} 含暂停，请单独运行带检查点的场景")
            if isinstance(st, dict):
                for field in ("wait_for", "expect"):
                    if field in st:
                        sc._condition_keys(st[field])
    if not cases and not pending:
        raise ValueError("计划缺少测试点")
    if any(not isinstance(item, dict) or not item.get("name") for item in pending):
        raise ValueError("pending 需要带 name 的测试点")
    return cases, pending


def schedule(cases):
    """按前置关系分批。显式共享资源、同一角色和串行步骤均不能并发。"""
    remaining = dict(cases)
    done = set()
    batches = []
    while remaining:
        ready = [k for k, v in remaining.items() if set(v.get("depends_on", [])) <= done]
        if not ready:
            raise ValueError("场景存在循环依赖或缺少前置：" + ", ".join(remaining))
        batch, busy = [], set()
        for key in sorted(ready, key=lambda k: remaining[k].get("risk") != "high"):
            data = remaining[key]
            if data.get("parallel") is not True:
                if not batch:
                    batch.append(key)
                break
            resources = set(data.get("resources", []))
            if data.get("role"):
                resources.add("role:" + data["role"])
            if resources & busy:
                continue
            batch.append(key)
            busy.update(resources)
        batches.append(batch)
        done.update(batch)
        for key in batch:
            del remaining[key]
    return batches


def preview(plan):
    cases, pending = build(plan)
    return {
        "feature": plan.get("feature"),
        "batches": schedule(cases),
        "pending": pending,
        "cases": {
            k: {
                field: v[field]
                for field in (
                    "source",
                    "risk",
                    "role",
                    "transitions",
                    "mutates",
                    "min_level",
                    "depends_on",
                    "resources",
                )
                if field in v
            }
            for k, v in cases.items()
        },
    }
