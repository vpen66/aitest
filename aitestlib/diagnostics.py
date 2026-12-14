"""只对证据归因，保留原始断言，不自动重发写入。"""

from urllib.parse import urlsplit


def diagnose(item):
    ev = item.get("evidence", {})
    requests = ev.get("requests", [])
    failed = " ".join(item.get("fails", []))
    wrote = bool(item.get("wrote") or any(r.get("method") not in ("GET", "HEAD", "OPTIONS") for r in requests))
    code, remedy = "ASSERTION_MISMATCH", "核对预期来源和实际结果"
    if item.get("paused"):
        code, remedy = "PAUSED", "核对检查点与当前业务记录"
    elif item.get("action") == "cleanup" or item.get("rolled_back") is False:
        code, remedy = "CLEANUP_FAILED", "暂停写操作并核对测试数据"
    elif any(r.get("status") in (401, 403) for r in requests):
        code, remedy = "ACCESS", "核对登录态和授权角色"
    elif any(r.get("error") for r in requests) or "请求失败" in failed:
        code, remedy = "NETWORK", "检查目标请求及读回结果"
    elif any(str(r.get("status")).startswith("5") for r in requests) or "接口状态 5" in failed:
        code, remedy = "HTTP_ERROR", "核对服务日志和请求标识"
    elif ("message 里" in failed and ev.get("notifications")) or (
        "notification 里" in failed and ev.get("messages")
    ):
        code, remedy = "FEEDBACK_CHANNEL", "核对提示通道，保留原断言"
    elif any(key in failed for key in ("找不到", "命中", "不可操作", "not-found", "遮挡")):
        code, remedy = "LOCATOR", "回读控件作用域、遮挡和组件配方"
    elif "同路径请求存在" in failed:
        code, remedy = "REQUEST_MISMATCH", "核对请求参数、来源和请求方法"
    elif any(key in failed for key in ("超时", "等待响应", "没抓到", "时间上限")):
        code, remedy = "TIMEOUT", "检查实际请求和页面就绪条件"
    elif "JSON " in failed:
        code, remedy = "CONTRACT", "核对业务字段、类型和契约版本"
    reconciliation = item.get("reconciliation")
    action = "verify_persistence" if wrote else "inspect_evidence"
    if reconciliation == "matched":
        action = "review_original_assertion"
    return {
        "category": code,
        "write_detected": wrote,
        "safe_to_retry": False,
        "readback": reconciliation,
        "next_action": action,
        "hint": remedy,
    }


def evidence(results):
    rows = []
    for item in results:
        row = {
            k: item[k]
            for k in (
                "index",
                "action",
                "ok",
                "ms",
                "action_ms",
                "observe_ms",
                "rolled_back",
                "irreversible",
                "paused",
                "diagnosis",
                "level",
                "cleanup_verified",
            )
            if k in item
        }
        row["requests"] = [
            {
                "method": r["method"],
                "path": urlsplit(r["url"]).path,
                "status": r.get("status"),
                "ms": r.get("ms"),
            }
            for r in item["evidence"].get("requests", [])
        ]
        if item["evidence"].get("shot"):
            row["shot"] = item["evidence"]["shot"]
        if not item["ok"]:
            row["diagnosis"] = diagnose(item)
        rows.append(row)
    return rows


def level(step):
    """就绪条件不计作业务验证。L4 和 L5 由跨步骤证据计算。"""
    if not isinstance(step, dict):
        return 0
    if "verify_persistence" in step:
        return 3
    if "layout" in step:
        return 1
    api = step.get("api") or {}
    spec = step.get("expect") or {}
    if api.get("expect_json"):
        return 3
    if isinstance(spec, dict):
        for key in ("request", "response"):
            target = spec.get(key) or {}
            if target.get("json") or target.get("body_json"):
                return 3
        if spec.keys() & {"request", "response", "no_write", "write"}:
            return 2
    if "expect_status" in api or api.get("expect_body") or "expect_schema" in api:
        return 2
    return int(bool(spec))
