"""场景步骤报告。"""
import json
import os


def write_report(results: list[dict], path: str, scenario_name: str = "", source: str | None = None,
                 skipped: int = 0, only: list[str] | None = None, notes: list[str] | None = None) -> str:
    passed = sum(1 for r in results if r["ok"])
    src = {"probe": "黑盒实验（probe）", "contract": "代码推导（contract）", "auto": "观测快照（auto）"}.get(source or "", source or "")
    lines = [f"# {scenario_name or 'aitest 报告'}", ""]
    if src:
        lines.append(f"来源：**{src}**")
        lines.append("")
    if skipped:
        lines.append(f"未执行：{skipped} 步（`--only {','.join(only or [])}` 之外）")
        lines.append("")
    for note in notes or []:
        lines.append(f"- {note}")
    if notes:
        lines.append("")
    elapsed = sum(r.get("ms", 0) for r in results)
    lines += [f"结果：**{passed}/{len(results)} 通过** · 步骤累计 {elapsed / 1000:.2f}s", "",
             "| # | 动作 | 结果 | 总 ms | 执行 / 观测 ms | 证据 |", "|---|---|---|---|---|---|"]
    for r in results:
        arg = json.dumps(r["arg"], ensure_ascii=False)[:60] if r["arg"] else ""
        arg = arg.replace("|", r"\|")
        ev = []
        if r["evidence"].get("requests"):
            for q in r["evidence"]["requests"][:2]:
                ev.append(f"{q['status']} {q['method']} {q['url'].split('?')[0][-40:]}")
        if r["evidence"].get("shot"):
            shot = r["evidence"]["shot"]
            try:
                shot_ref = os.path.relpath(shot, os.path.dirname(path) or ".")
            except ValueError:
                # Windows：截图与报告不在同一盘符时求不出相对路径
                shot_ref = os.path.abspath(shot)
            ev.append(f"![shot]({shot_ref.replace(os.sep, '/')})")
        status = "PASS" if r["ok"] else ("**PAUSED**" if r.get("paused") else "**FAIL**")
        delay = f"{r['action_ms']} / {r['observe_ms']}" if "observe_ms" in r else "—"
        lines.append(f"| {r['index']} | `{r['action']}` {arg} | {status} "
                     f"| {r.get('ms', 0)} | {delay} | {' '.join(ev)} |")
    writes = [r for r in results if r.get("wrote")]
    if writes:
        lines += ["", "## 写操作与回滚", "", "| # | 写请求 | 回滚状态 |", "|---|---|---|"]
        cleanup_done = any(item["action"] == "cleanup" and item["ok"] for item in results)
        verified = any(item.get("cleanup_verified") for item in results)
        for r in writes:
            mark = ("已执行回滚，待核对" if r.get("rolled_back") else "已验证清理" if verified else "cleanup 已执行，待核对" if cleanup_done and r.get("cleanup_pending")
                    else "待 cleanup" if r.get("cleanup_pending") else "**未回滚**")
            for w in r["wrote"]:
                lines.append(f"| {r['index']} | {w['status']} {w['method']} `{w['url'][-70:]}` | {mark} |")
        pending = any(not r.get("rolled_back") and not (r.get("cleanup_pending") and cleanup_done) for r in writes)
        if pending:
            lines += ["", "存在尚未确认清理的写操作。"]

    fails = [r for r in results if not r["ok"]]
    if fails:
        lines += ["", "## 失败详情", ""]
        for r in fails:
            lines.append(f"### #{r['index']} `{r['action']}`")
            if info := r.get("diagnosis"):
                lines.append(f"- {info['category']} · {info['hint']} · {info['next_action']}")
            if r.get("reconciliation"):
                lines.append(f"- 清理前只读回查 {r['reconciliation']}，保留原失败结论。")
            for f in r["fails"]:
                lines.append(f"- {f}")
            for k in ("notifications", "messages", "errors"):
                if r["evidence"].get(k):
                    lines.append(f"- {k}: {r['evidence'][k]}")
            lines.append("")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path
