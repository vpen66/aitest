"""确定性测试设计。动作参数和预期由规则作者提供。"""

from collections import deque
from itertools import combinations, product
from math import prod


STRATEGIES = {
    "normal": "完整合法输入和成功结果",
    "required": "逐一留空必填项，验证拒绝原因和无业务写入",
    "equivalence": "空值、非法格式、合法等价类",
    "boundary": "下界、临界值及相邻值",
    "decision": "交叉条件与隐藏字段清理",
    "pairwise": "覆盖所有字段值对",
    "state": "进入、取消、切换记录、重新进入及禁止的状态转换",
    "duplicate": "重复业务键和重复提交，检查实际记录数",
    "persistence": "按业务键刷新查询并核对详情",
    "consistency": "输入、请求体、列表与详情一致",
    "role": "按授权角色核对可见性和操作结果",
    "isolation": "对照两组隔离数据，核对未操作记录保持不变",
    "workflow": "上下游业务状态与日志",
    "recovery": "中断后的状态和恢复路径",
    "layout": "小视口遮挡、溢出和可点击性",
    "metamorphic": "改变无关条件后核对不变量",
    "race": "快速切换查询条件后只展示最后一次结果",
}


def pairwise(factors):
    if not isinstance(factors, dict) or not 2 <= len(factors) <= 12:
        raise ValueError("pairwise 需要 2–12 个参数")
    if any(not isinstance(v, list) or not v for v in factors.values()):
        raise ValueError("pairwise 参数需要非空候选列表")
    sizes = [len(v) for v in factors.values()]
    if prod(sizes) > 4096 or sum(sizes) > 128:
        raise ValueError("组合过多，请按业务拆分规则")
    pairs = list(combinations(range(len(factors)), 2))
    rows = {row: {(i, row[i], j, row[j]) for i, j in pairs} for row in product(*(range(n) for n in sizes))}
    missing = set().union(*rows.values())
    while missing:
        best = max(rows, key=lambda row: len(rows[row] & missing))
        missing.difference_update(rows.pop(best))
        yield {name: factors[name][i] for name, i in zip(factors, best)}


def design(rule):
    for strategy in ("decision", "equivalence"):
        rows = rule.get(strategy, [])
        if not isinstance(rows, list):
            raise ValueError(f"{strategy} 需要由输入和预期组成的行列表")
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict) or not isinstance(row.get("input"), dict) or not row.get("expected"):
                raise ValueError(f"{strategy} 行需要 input 和 expected")
            if not isinstance(row["expected"], dict) or row["input"].keys() & row["expected"].keys():
                raise ValueError("输入和预期参数不能冲突")
            yield {"id": row.get("id", f"{strategy}-{i}"), "with": {**row["input"], **row["expected"]}}
    if "pairwise" in rule:
        for i, values in enumerate(pairwise(rule["pairwise"]), 1):
            yield {"id": f"pair-{i}", "with": values}


def state_paths(graph):
    """按最短前置路径覆盖声明的边，包括回边。不可达边留给报告。"""
    start, edges = graph["start"], graph["transitions"]
    depth = graph.get("max_depth", 6)
    budget = graph.get("max_paths", 40)
    if not isinstance(edges, list) or len(edges) > 500 or not 1 <= depth <= 30 or not 1 <= budget <= 500:
        raise ValueError("状态图最多 500 条边，路径深度 1–30，预算 1–500")
    identifiers = set()
    for edge in edges:
        if not isinstance(edge, dict) or not all(isinstance(edge.get(k), str) and edge[k] for k in ("id", "from", "to")):
            raise ValueError("每条转换需提供 id、from 和 to")
        if edge["id"] in identifiers:
            raise ValueError(f"重复状态转换 {edge['id']}")
        identifiers.add(edge["id"])
    queue = deque([(start, [])])
    visited, paths = {start}, {}
    while queue and len(paths) < budget:
        state, path = queue.popleft()
        for edge in edges:
            if edge["from"] != state or len(path) >= depth or len(paths) >= budget:
                continue
            steps = path + [edge]
            paths[edge["id"]] = steps
            if edge["to"] not in visited and not edge.get("forbidden"):
                visited.add(edge["to"])
                queue.append((edge["to"], steps))
    return paths


def candidates(feature, operations, strategies=None, fields=()):
    if strategies is None:
        strategies = list(STRATEGIES)
    if not isinstance(operations, list) or not isinstance(strategies, list):
        raise ValueError("operations 和 strategies 必须是列表")
    for op in operations:
        for strategy in strategies:
            if strategy not in STRATEGIES:
                raise ValueError(f"未知测试策略 {strategy}")
            labels = [f["label"] for f in fields if f.get("required")] if strategy == "required" else []
            for label in labels or [""]:
                yield {
                    "name": " / ".join(filter(None, (feature, op, label, STRATEGIES[strategy]))),
                    "strategy": strategy,
                    "risk": "high"
                    if strategy in ("isolation", "role", "persistence", "duplicate", "workflow")
                    else "normal",
                }


def from_snapshot(snapshot):
    """仅使用标签生成候选。输入值、请求、页面文案都不能升级为可执行指令。"""
    controls = snapshot["controls"].values()
    fields = [v for v in controls if v.get("label")]
    buttons = list(dict.fromkeys(v["text"] for v in controls if v.get("text")))
    feature = snapshot.get("layer") or snapshot.get("title") or snapshot.get("route") or "当前页"
    pending = []
    for name in buttons[:20]:
        strategies = ["normal"]
        if any(
            key in name.lower() for key in ("保存", "提交", "新增", "编辑", "save", "submit", "create", "edit")
        ):
            strategies += ["required", "boundary", "duplicate", "persistence", "consistency"]
        elif any(key in name.lower() for key in ("查询", "搜索", "filter", "search")):
            strategies += ["equivalence", "race", "isolation"]
        elif any(key in name.lower() for key in ("取消", "关闭", "cancel", "close")):
            strategies += ["state", "metamorphic"]
        pending.extend(candidates(feature, [name], strategies, fields))
    if not buttons or snapshot.get("table"):
        pending.extend(candidates(feature, ["页面"], ["layout", "consistency"], fields))
    return {"version": 1, "feature": feature, "pending": pending}
