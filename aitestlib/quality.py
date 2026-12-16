"""按测试点统计，保留未测范围。执行中断和证据不足不能算通过。"""

import json
from pathlib import Path
import time
from uuid import uuid4

from . import scenario as sc, suite
from .diagnostics import evidence
from .planning import build, schedule
from .history import regression_check


def coverage(rows):
    total = len(rows)
    ran = sum(r["status"] in ("passed", "failed", "insufficient") for r in rows)
    passed = sum(r["status"] == "passed" for r in rows)
    return {
        "passed_pct": round(100 * passed / total, 1) if total else None,
        "total": total,
        "executed": ran,
        "coverage_pct": round(100 * ran / total, 1) if total else None,
        **{
            key: sum(r["status"] == key for r in rows)
            for key in ("passed", "failed", "insufficient", "pending", "blocked", "error")
        },
    }


def describe(results, data, previous):
    achieved = max((item.get("level", 0) for item in results), default=0)
    wrote = False
    restored = "not_needed"
    for item in results:
        if wrote and item["action"] == "verify_persistence" and item["ok"]:
            achieved = 4
        if item.get("wrote"):
            wrote = True
            restored = "executed" if item.get("rolled_back") else "unknown"
        if item["action"] == "cleanup":
            restored = "verified" if item.get("cleanup_verified") else "executed" if item["ok"] else "failed"
    if (
        all(item["ok"] for item in results)
        and achieved >= 3
        and data.get("role")
        and any(
            previous[k].get("role") not in (None, data["role"]) and previous[k].get("level", 0) >= 3
            for k in data.get("depends_on", [])
        )
    ):
        achieved = 5
    status = "passed"
    if not results or any(not r["ok"] for r in results):
        status = "failed"
    elif (
        restored == "unknown"
        or achieved < data.get("min_level", 1)
        or data.get("confirmed") is False
        or data["source"] in ("auto", "probe", "observation")
    ):
        status = "insufficient"
    return {
        "reason": f"需要 L{data.get('min_level', 1)} 或确认来源" if status == "insufficient" else "",
        "level": achieved,
        "status": status,
        "restore": restored,
        "steps": evidence(results),
        "action_ms": sum(r.get("action_ms", 0) for r in results),
        "observe_ms": sum(r.get("observe_ms", 0) for r in results),
    }


async def execute(plan, engine, folder, *, stop=None, workers=None, model=None):
    cases, pending = build(plan)
    batches = schedule(cases)
    if not cases:
        raise ValueError("只有待确认测试点，不能执行")
    roles = {w.scope: w for w in workers or []}
    for key, data in cases.items():
        if data.get("role") and data["role"] not in roles:
            raise ValueError(f"{key} 没有对应 role 的 worker")
        if workers and data.get("parallel"):
            suite.validate_parallel(data, key, workers)
    started_ns = time.time_ns()
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8]
    directory = Path(folder) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    previous = None
    if plan.get('site') and plan.get('feature'):
        previous = regression_check(str(folder), plan['site'], plan['feature'], list(cases))
    start = time.monotonic()
    rows = {
        k: {
            "id": k,
            "name": v.get("name", k),
            "risk": v.get("risk", "normal"),
            "source": v["source"],
            "role": v.get("role"),
            "status": "blocked",
            "transitions": v.get("transitions", []),
        }
        for k, v in cases.items()
    }
    halted = False
    budget = plan.get("budget_seconds")

    def expired():
        return budget is not None and time.monotonic() - start >= budget

    async def run_one(case, eng, worker=None):
        name, data = case
        row = rows[name]
        if expired() or stop and stop.is_set():
            return 1, True
        at = time.monotonic()
        if worker:
            data = {**data, "vars": {**data.get("vars", {}), **worker.variables, "aitest_run_id": run_id}}
            row["worker"] = worker.scope
        try:
            results = await sc.run(
                eng,
                data,
                shots_dir=str(directory / name),
                verbose=False,
                stop_on_fail=True,
                stop_requested=stop,
            )
            row.update(describe(results, data, rows))
            row["report"] = sc.write_report(
                results, str(directory / (name + ".md")), row["name"], data["source"]
            )
            unsafe = row["restore"] in ("unknown", "failed") or any(
                r.get("rolled_back") is False for r in results
            )
            return int(row["status"] != "passed"), unsafe
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            row.update(status="error", reason=str(exc)[:200])
            return 1, True
        finally:
            row["ms"] = round((time.monotonic() - at) * 1000)

    for batch in batches:
        if halted or expired() or stop and stop.is_set():
            break
        active = []
        for key in batch:
            missing = [k for k in cases[key].get("depends_on", []) if rows[k]["status"] != "passed"]
            if missing:
                rows[key]["reason"] = "前置未通过 " + ", ".join(missing)
            else:
                active.append((key, cases[key]))
        if not active:
            continue
        if workers:
            try:
                if all(data.get("parallel") and not data.get("role") for _, data in active):
                    _, halted = await suite.run_parallel(active, workers, run_one)
                else:
                    for case in active:
                        worker = roles.get(case[1].get("role"), workers[0])
                        _, halted = await suite.run_parallel([case], [worker], run_one)
                        if halted:
                            break
            except (ValueError, OSError, RuntimeError) as exc:
                halted = True
                for key, _ in active:
                    if rows[key]["status"] == "blocked":
                        rows[key]["reason"] = str(exc)[:200]
        else:
            for case in active:
                _, halted = await run_one(case, engine)
                if halted or expired() or stop and stop.is_set():
                    break
    for row in rows.values():
        if row["status"] == "blocked" and not row.get("reason"):
            row["reason"] = "执行已取消" if stop and stop.is_set() else "因身份或写入风险停止后续运行"
            if expired():
                row["reason"] = "已用完计划的执行时间预算"
    if previous:
        pending = list(pending)
        for issue in previous['unresolved']:
            if issue['id'] in previous['missing'] and not any(p.get('id') == issue['id'] for p in pending):
                pending.append({**issue, 'name': '历史失败未复测 · ' + issue['name'],
                                'reason': f"历史用例 {issue['id']}，来源 {issue['source_run']}"})
    items = list(rows.values()) + [
        {**item, "id": f"pending-{i}", "status": "pending"} for i, item in enumerate(pending, 1)
    ]
    summary = {
        "run_id": run_id,
        "started_ns": started_ns,
        "feature": plan.get("feature", "测试计划"),
        "model": model,
        "site": plan.get("site"),
        "version": plan.get("revision"),
        "elapsed_ms": round((time.monotonic() - start) * 1000),
        "total": coverage(items),
        "high_risk": coverage([r for r in items if r.get("risk") == "high"]),
        "cases": items,
        "directory": str(directory.resolve()),
    }
    summary["status"] = "passed" if summary["total"]["passed"] == len(items) else "review"
    if previous:
        summary['regression_missing'] = previous['missing']
        summary['history_warnings'] = previous['unreadable']
        if previous['unreadable']:
            summary['status'] = 'review'
    save(summary, directory)
    return summary


def save(summary, directory):
    directory = Path(directory)
    data = json.dumps(summary, ensure_ascii=False, indent=2)
    (directory / "quality.json").write_text(data + "\n", encoding="utf-8")
    counts = summary["total"]
    conclusion = (
        "计划内所有测试点均通过" if summary["status"] == "passed" else "仍有未通过或未完成的测试点，请核对下表"
    )
    lines = [
        f"# {summary['feature']} · 质量报告",
        "",
        f"**{conclusion}**",
        "",
        f"计划内已执行 {counts['executed']}/{counts['total']}，通过 {counts['passed']}，失败 {counts['failed']}，"
        f"证据不足 {counts['insufficient']}，待确认 {counts['pending']}，阻塞 {counts['blocked']}，执行错误 {counts['error']}。",
        f"计划执行率 {counts['coverage_pct']}%，计划通过率 {counts['passed_pct']}%。",
        f"高风险已执行 {summary['high_risk']['executed']}/{summary['high_risk']['total']}，耗时 {summary['elapsed_ms']} ms。",
        "",
        "| 测试点 | 风险 | 结果 | 证据 | 清理 | 诊断或未测原因 |",
        "|---|---|---|---|---|---|",
    ]
    defects = ["# 待核对问题", ""]
    if summary.get('history_warnings'):
        lines.insert(3, f"历史报告读取失败 {len(summary['history_warnings'])} 份，详见 quality.json。")
    for row in summary["cases"]:
        title = row["name"].replace("|", "\\|").replace("\n", " ")
        link = f"[{title}]({row['id']}.md)" if row.get("report") else title
        failures = [st for st in row.get("steps", []) if not st["ok"]]
        reasons = [st["diagnosis"]["category"] for st in failures]
        if row.get("transitions"):
            reasons.append(" → ".join(row["transitions"]))
        lines.append(
            f"| {link} | {row.get('risk', 'normal')} | {row['status']} | L{row.get('level', 0)} | "
            f"{row.get('restore', '—')} | {row.get('reason') or ', '.join(reasons)} |"
        )
        for step in failures:
            issue = step["diagnosis"]
            defects.extend(
                [
                    f"## {link} · {issue['category']}",
                    "",
                    f"依据 {row['source']}",
                    f"复现至第 {step['index']} 步 `{step['action']}`，见步骤报告内的预期、实际和截图。",
                    f"建议 {issue['hint']}。下一步 {issue['next_action']}。",
                    "",
                ]
            )
    for name, body in [("quality", lines), ("defects", defects)]:
        (directory / (name + ".md")).write_text("\n".join(body) + "\n", encoding="utf-8")
