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


def regression_check(folder, site, feature, case_ids=(), reports=()):
    """同一站点和功能按稳定用例 ID 追踪，手写报告只作提示。"""
    import re

    if not all(isinstance(key, str) and key.strip() for key in (folder, site, feature)):
        raise ValueError('需要报告根目录 folder、site 和 feature')
    for values in (case_ids, reports):
        if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v for v in values):
            raise ValueError('case_ids 和 reports 需要字符串数组')
    root = Path(folder).resolve()
    if not root.is_dir():
        raise ValueError('报告根目录不存在')
    runs, issues, warnings, manual = [], {}, [], {}
    for file in root.glob('*/quality.json'):
        try:
            run = json.loads(file.read_text(encoding='utf-8'))
            if not isinstance(run, dict) or not isinstance(run.get('cases'), list):
                raise ValueError('缺少 cases')
            if run.get('site') == site and run.get('feature') == feature:
                runs.append(run)
        except (OSError, ValueError):
            warnings.append(str(file))
    for run in sorted(runs, key=lambda r: (str(r.get('run_id', ''))[:15], r.get('started_ns', 0))):
        for row in run['cases']:
            if not isinstance(row, dict) or not isinstance(row.get('id'), str):
                continue
            key = row['id']
            if row.get('status') == 'failed':
                issues[key] = {'id':key, 'name':row.get('name',key), 'risk':row.get('risk','normal'),
                               'source_run':run.get('run_id')}
            elif row.get('status') == 'passed':
                issues.pop(key, None)
    for name in reports:
        file = (root / name).resolve()
        if root not in file.parents or file.suffix != '.md':
            raise ValueError('手写报告必须是 folder 下的 Markdown 文件')
        try:
            lines = file.read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeError):
            warnings.append(str(file.relative_to(root)))
            continue
        for line in lines:
            heading = re.match(r'^#{2,6}\s+(D\d+)\s+(.+)', line)
            cells = [s.strip() for s in line.strip('|').split('|')]
            if heading:
                key, title = heading.groups()
            elif len(cells) >= 3 and re.fullmatch(r'D\d+', cells[0]):
                key, title = cells[0], cells[2]
            else:
                continue
            source = str(file.relative_to(root))
            if heading or (source, key) not in manual:
                manual[source, key] = {'report':source, 'ref':key, 'title':title[:150]}
    return {'runs':len(runs), 'unresolved':list(issues.values()), 'missing':[k for k in issues if k not in case_ids],
            'manual_review':list(manual.values()), 'unreadable':warnings}
