"""明确加载知识文件，按项目和修订版隔离业务规则。历史失败只提供候选。"""

import json
from pathlib import Path
from statistics import median

import yaml


def load_plan(path=None, plan=None, knowledge=None):
    if bool(path) == (plan is not None):
        raise ValueError("请选择 path 或 plan")
    if path:
        plan = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ValueError("计划需要 YAML 对象")
    if not knowledge:
        return plan
    memory = yaml.safe_load(Path(knowledge).read_text(encoding="utf-8"))
    if not isinstance(memory, dict):
        raise ValueError("知识库需要 YAML 对象")
    if not all(plan.get(k) and plan[k] == memory.get(k) for k in ("feature", "site", "revision")):
        raise ValueError("知识库的 site、feature、revision 必须与计划一致")
    shared = memory.get("actions", {})
    if shared.keys() & plan.get("actions", {}).keys():
        raise ValueError("知识库与计划动作重名")
    approved = [r for r in memory.get("rules", []) if r.get("confirmed") is True]
    pending = [{"name": r.get("name", r["id"])} for r in memory.get("rules", []) if r not in approved]
    return {
        **plan,
        "actions": {**shared, **plan.get("actions", {})},
        "rules": plan.get("rules", []) + approved,
        "pending": plan.get("pending", []) + pending + memory.get("defects", []),
    }


def history(folder, feature=None):
    runs = []
    for file in sorted(Path(folder).glob("*/quality.json")):
        report = json.loads(file.read_text(encoding="utf-8"))
        if not feature or feature == report["feature"]:
            runs.append(report)
    runs.sort(key=lambda r: (r["run_id"][:15], r.get("started_ns", 0)))
    models = {}
    for run in runs:
        label = run.get("model") or "unlabeled"
        models.setdefault(label, []).append(run)
    return {
        "runs": [
            {k: r.get(k) for k in ("run_id", "feature", "version", "model", "elapsed_ms", "total")}
            for r in runs
        ],
        "models": {
            label: {
                "runs": len(group),
                "median_ms": median(r["elapsed_ms"] for r in group),
                "passed": sum(r["total"]["passed"] for r in group),
                "executed": sum(r["total"]["executed"] for r in group),
            }
            for label, group in models.items()
        },
        "regressions": regressions(runs),
    }


def regressions(runs):
    previous, changes = {}, []
    for run in runs:
        for row in run["cases"]:
            key = (run["feature"], run.get("site"), row["id"])
            if previous.get(key) == "passed" and row["status"] == "failed":
                changes.append({"id": row["id"], "feature": key[0], "run": run["run_id"], "risk": row["risk"]})
            previous[key] = row["status"]
    return changes


def learn(report):
    return {
        "feature": report["feature"],
        "revision": report.get("version"),
        "site": report.get("site"),
        "defects": [
            {
                "name": "复查 " + r["name"],
                "risk": r.get("risk", "normal"),
                "id": r["id"],
                "source_run": report["run_id"],
                "confirmed": False,
                "sequence": [s["action"] for s in r.get("steps", [])],
                "diagnoses": [s["diagnosis"]["category"] for s in r.get("steps", []) if not s["ok"]],
            }
            for r in report["cases"]
            if r["status"] == "failed"
        ],
    }
