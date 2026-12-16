"""明确加载知识文件，按项目和修订版隔离业务规则。历史失败只提供候选。"""

import json
import re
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

    if not all(isinstance(key, str) and key.strip() for key in (folder, site, feature)):
        raise ValueError('需要报告根目录 folder、site 和 feature')
    for values in (case_ids, reports):
        if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v for v in values):
            raise ValueError('case_ids 和 reports 需要字符串数组')
    root = Path(folder).resolve()
    if not root.is_dir():
        raise ValueError('报告根目录不存在')
    warnings = []
    runs = [run for run in _reports(root, site, warnings) if run.get('feature') == feature]
    issues = _unresolved(runs)
    manual = _manual(root, reports, warnings)
    return {'runs':len(runs), 'unresolved':list(issues.values()), 'missing':[k for k in issues if k not in case_ids],
            'manual_missing':sorted({m['ref'] for m in manual.values()} - set(case_ids)),
            'manual_review':list(manual.values()), 'unreadable':warnings}


def _reports(root, site, warnings):
    for file in root.glob('*/quality.json'):
        if root not in file.resolve().parents:
            continue
        try:
            run = json.loads(file.read_text(encoding='utf-8'))
            if not isinstance(run, dict) or not isinstance(run.get('cases'), list):
                raise ValueError('缺少 cases')
            if run.get('site') == site:
                yield run
        except (OSError, ValueError):
            warnings.append(str(file.relative_to(root)))


def _unresolved(runs):
    issues = {}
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
    return issues


def _manual(root, reports, warnings):
    manual = {}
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
            heading = re.match(r'^#{2,6}\s+((?:D|FT-|BUG-)\d+)\s+(.+)', line)
            cells = [s.strip().strip('*`') for s in line.strip().strip('|').split('|')]
            label = re.fullmatch(r'((?:D|FT-|BUG-)\d+)(?:\s+(.+))?', cells[0])
            if heading:
                key, title = heading.groups()
            elif label and len(cells) >= 2:
                key, title = label.groups()
                title = title or cells[min(2,len(cells)-1)]
            else:
                continue
            source = str(file.relative_to(root))
            if heading or (source, key) not in manual:
                manual[source, key] = {'report':source, 'ref':key, 'title':title[:150]}
    return manual


def startup_review(origin, site=None, project='.'):
    """首次接管时仅载入已与当前 origin 绑定的回归记录。"""
    from .paths import resolve, site_table, load_config, origin_of

    if not origin_of(origin):
        return {}
    selected = resolve(project, site=site, origin=origin)
    config = site_table(load_config(project)).get(selected.name, {})
    folder = selected.root / 'reports'
    if not folder.is_dir():
        return {}
    bound = selected.name and isinstance(config, dict) and origin_of(config.get('origin')) == origin
    folder = folder.resolve()
    groups, manual, warnings = {}, [], []
    for report in _reports(folder, selected.name if bound else origin, warnings):
        feature = report.get('feature')
        if isinstance(feature, str) and feature:
            groups.setdefault(feature, []).append(report)
    # 手写报告只有在显式绑定的站点目录或报告头声明了当前来源时才可引入。
    for file in sorted(folder.glob('*/*.md'), reverse=True)[:20]:
        if folder.resolve() not in file.resolve().parents:
            continue
        try:
            with file.open(encoding='utf-8') as stream:
                head = stream.read(1024)
            pages = re.findall(r'(?im)^\s*[-*]?\s*(?:页面|站点|page|origin)\s*[：:]\s*[`<]?(https?://[^\s`<>，）]+)', head)
            origins = {origin_of(url) for url in pages or re.findall(r'https?://[^\s`<>，）]+', head)}
            if (not origins and bound) or origins == {origin}:
                manual.append(str(file.relative_to(folder)))
        except (OSError, ValueError):
            warnings.append(file.parent.name)
    issues = [{'feature': feature, **item} for feature, runs in groups.items()
              for item in _unresolved(runs).values()]
    notes = list(_manual(folder, manual, warnings).values())
    if not (issues or notes or warnings):
        return {}
    return {'unresolved':issues[:20], 'manual_review':notes[:20], 'unreadable':warnings[:10],
            'more':len(issues)>20 or len(notes)>20 or len(warnings)>10}
