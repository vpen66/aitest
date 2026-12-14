"""场景文件：YAML → 步骤 → 断言 → 报告。

一个场景 = 一串意图 + 一串期望。每条步骤自动带上：
  · 提示语（notification/message/error）
  · 本步产生的请求（方法/路径/状态/请求体/响应体）
  · 失败的截图
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import time
from contextlib import nullcontext

import yaml

from .contracts import check_api, find_request
from .duration import parse_wait_seconds
from .journal import Journal, render
from .actions import BROWSER_ACTIONS, _await_feedback, _run_sub, execute_action, validate, readback
from .observations import _NETWORK_CHECKS, _condition_keys, check, observe
from .scenario_spec import (ACTION_KEYS, CONTROL_ACTIONS, _ignored_write, bind_parameters, load,
                            parameter_names, parse_step, select_steps, tag_blocks)
from .step_report import write_report
from .diagnostics import diagnose, level

__all__ = ['ACTION_KEYS', 'CONTROL_ACTIONS', 'check', 'load', 'parameter_names', 'tag_blocks', 'write_report',
           'yaml', 'run', 'parse_step', 'select_steps', 'bind_parameters', 'observe', 'execute_action', 'validate']


async def run(engine, scenario: dict, shots_dir: str | None = None, stop_on_fail: bool = False,
              verbose: bool = True, allow_irreversible: bool = False,
              only: list[str] | None = None, *, full_snapshot: bool = False,
              journal: Journal | None = None, stop_requested: asyncio.Event | None = None) -> list[dict]:
    bind_parameters(scenario)
    if problem := validate(scenario, allow_irreversible):
        raise ValueError(problem)
    with journal if journal else nullcontext():
        results = await _run(engine, scenario, shots_dir, stop_on_fail, verbose,
                          allow_irreversible, only, full_snapshot, journal, stop_requested)
    for item in results:
        if not item["ok"]:
            item["diagnosis"] = diagnose(item)
    return results


async def _run(engine, scenario, shots_dir, stop_on_fail, verbose,
               allow_irreversible, only, full_snapshot, journal, stop_requested):
    results: list[dict] = []
    steps = scenario.get("steps") or []
    picked, skipped = select_steps(steps, only)
    if skipped and verbose:
        print(f"· --only {','.join(only or [])}：跳过 {skipped} 步"
              f"（第一个 tag 之前的步骤照常执行）")
    if not picked:
        raise ValueError("场景没有可执行步骤")
    if not shots_dir:
        from . import paths

        shots_dir = str(paths.root() / "shots")
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)

    variables = dict(scenario.get("vars") or {})
    if journal:
        account = render(scenario.get("resume_guard"), variables)
        if not account or _condition_keys(account) & _NETWORK_CHECKS:
            raise ValueError("启用检查点需要 resume_guard 页面条件，用于核对账号或工作区")
        # 回放前核对当前站点和账户，再读取或创建检查点。
        _, failures = await observe(engine, account, engine.mark(), 1.5)
        if failures:
            raise ValueError("检查点预检失败：" + "；".join(failures))
        journal.open(await engine.ev("location.href"))
        variables.update(journal.data["variables"])
        status = journal.data["status"]
        if status in {"cleanup", "rollback", "failed"}:
            raise ValueError(f"检查点状态为 {status}，请核对测试数据后开启新运行")
        if journal.data["status"] == "passed":
            return [{"index": 0, "action": "resume", "arg": None, "ok": True, "ms": 0,
                     "fails": [], "evidence": {}}]

    prev_mark = None
    write_cursor = engine.mark()
    for i, raw_step in picked:
        if stop_requested and stop_requested.is_set():
            if not results and not (journal and journal.data["confirmed"]):
                return [{"index": i, "action": "cancelled", "arg": None, "ok": False,
                         "fails": ["客户端已取消，场景未开始"], "ms": 0, "evidence": {}}]
            break
        if journal and i <= journal.data["confirmed"]:
            continue
        rollback = raw_step.get("rollback") if isinstance(raw_step, dict) else None
        try:
            # 回滚可能要用本步即将 capture 的业务标识。
            source = {k: v for k, v in raw_step.items() if k != "rollback"} if rollback else raw_step
            step = render(source, variables)
        except ValueError as e:
            results.append({"index": i, "action": parse_step(raw_step)[0], "arg": None,
                            "ok": False, "fails": [str(e)], "ms": 0, "evidence": {},
                            "paused": bool(journal)})
            if journal:
                return results
            break
        name, arg = parse_step(step)

        mark = engine.mark()
        # expect 步骤要能看到「上一个动作」产生的请求
        ref_mark = prev_mark if prev_mark is not None else mark
        t0 = time.monotonic()
        options = step if isinstance(step, dict) else {}
        condition = options.get("wait_for")
        expect = arg if name == "expect" else options.get("expect")
        d = {}
        rec = {"index": i, "action": name, "arg": arg, "ok": True, "fails": [], "evidence": {}}
        recovering = bool(journal and journal.data["in_flight"] == i)
        if name == "pause" and recovering:
            reason = arg.get("reason") or "等待外部动作"
            try:
                spec = arg["resume_when"]
                if _condition_keys(spec) & _NETWORK_CHECKS:
                    raise ValueError("resume_when 只能使用当前页面状态条件")
                _, failures = await observe(engine, spec, mark, 1.5)
            except Exception as e:
                failures = [str(e)]
            if failures:
                rec.update(ok=False, paused=True, fails=[reason, *failures])
            else:
                journal.save(confirmed=i, in_flight=None, variables=variables, status="running")
        elif name == "pause":
            if journal:
                journal.save(in_flight=i, status="paused")
            rec.update(ok=False, paused=True, fails=[arg.get("reason") or "等待外部动作"])
        elif recovering:
            try:
                spec = options.get("recover_when")
                if not spec or _condition_keys(spec) & _NETWORK_CHECKS:
                    raise ValueError("请核对上次动作结果。该步骤需要 recover_when 页面条件才能续跑")
                if options.get("capture"):
                    raise ValueError("上次动作的业务标识尚未保存，已暂停，避免重复提交")
                _, failures = await observe(engine, spec, mark, 1.5)
            except Exception as e:
                failures = [str(e)]
            if failures:
                rec.update(ok=False, paused=True, fails=failures)
            else:
                journal.save(confirmed=i, in_flight=None, variables=variables, status="running")
        if name == "pause" or recovering:
            rec["ms"] = int((time.monotonic() - t0) * 1000)
            results.append(rec)
            if verbose:
                print(f"[{i:02d}] {'PAUSED' if rec.get('paused') else 'PASS'} {name} {'；'.join(rec['fails'])}")
            if rec.get("paused"):
                return results
            prev_mark = None
            continue
        try:
            timeout = float(options.get("timeout", 3.0 if condition is not None else 1.5))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout 必须为有限正数（秒）")
            for spec in (condition, expect):
                if spec is not None:
                    _condition_keys(spec)
            capture = options.get("capture")
            response_spec = condition.get("response") if isinstance(condition, dict) else None
            if capture is not None and (not isinstance(capture, dict) or not capture or not response_spec
                                        or not all(isinstance(p, str) and p for p in capture.values())):
                raise ValueError("capture 需要 wait_for.response 和非空 JSON 字段映射")
            if capture:
                condition = {**condition, "response": {**response_spec, "body_ready": True}}
            if journal and name in (BROWSER_ACTIONS | {"api"}):
                journal.save(in_flight=i, variables=variables, status="running")
            if name in BROWSER_ACTIONS:
                await execute_action(engine, name, arg, conditioned=bool(condition))
            elif name == "wait":
                await asyncio_sleep(parse_wait_seconds(arg))
            elif name == "shot":
                shot_name = str(arg or "shot")
                if "/" in shot_name or os.sep in shot_name or shot_name.endswith(".png"):
                    path = shot_name
                    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                else:
                    path = os.path.join(shots_dir, f"{i:02d}-{shot_name}.png")
                await engine.shot(path)
                rec["evidence"]["shot"] = path
            elif name == "api":
                spec = arg if isinstance(arg, dict) else {}
                res = await engine.api(spec.get("method", "GET"), spec.get("path", ""),
                                       spec.get("body"), spec.get("base"))
                rec["evidence"]["api"] = res
                if errors := check_api(spec, res):
                    rec["ok"] = False
                    rec["fails"].extend(errors)
            elif name == "verify_persistence":
                outcome = await readback(engine, arg)
                rec["evidence"]["readback"] = outcome
                rec["fails"].extend(outcome["fails"])
                rec["ok"] = not outcome["fails"]
            elif name == "layout":
                from .inspection import layout
                issues = await layout(engine, **(arg or {}))
                rec["evidence"]["layout"] = issues
                if issues:
                    rec.update(ok=False, fails=["布局异常 " + str(issue) for issue in issues[:5]])
            elif name == "expect":
                pass
            elif name == "dump":
                rec["evidence"]["dump"] = True
            else:
                rec["ok"] = False
                rec["fails"].append(f"未知步骤 {name}")
        except Exception as e:
            rec["ok"] = False
            rec["fails"].append(str(e)[:300])

        rec["action_ms"] = int((time.monotonic() - t0) * 1000)
        observed_at = time.monotonic()
        checks_mark = ref_mark if name == "expect" else mark
        if rec["ok"]:
            try:
                for spec in (condition, expect):
                    if spec is None:
                        continue
                    snapshot, fails = await observe(engine, spec, checks_mark, timeout)
                    d.update(snapshot)
                    if fails:
                        rec["ok"] = False
                        rec["fails"].extend(fails)
                        break
                if rec["ok"] and capture:
                    request = find_request(engine, response_spec, checks_mark)
                    if request.get("resp_truncated"):
                        raise ValueError("响应不完整或已从缓存淘汰，请缩小查询范围")
                    body = json.loads(request["resp"])
                    values = {}
                    for key, path in capture.items():
                        value = body
                        for part in str(path).split("."):
                            value = value[int(part)] if isinstance(value, list) else value[part]
                        if not isinstance(value, (str, int, float, bool)):
                            raise ValueError(f"capture {key} 只能提取标量值")
                        values[key] = value
                    variables.update(values)
                    rec["captured"] = values
            except Exception as e:
                rec["ok"] = False
                rec["fails"].append(f"回读失败：{str(e)[:250]}")
        rec["observe_ms"] = int((time.monotonic() - observed_at) * 1000)

        # 探索或失败才取完整页面。常规动作复用断言快照或只取轻量状态。
        try:
            if name == "dump" or (full_snapshot and name != "expect"):
                d = await _await_feedback(engine) if name == "submit" and not d else await engine.dump()
            elif not d and name in ("goto", "click", "open", "submit", "cancel", "upload") and rec["ok"]:
                d = await engine.state()
            elif not rec["ok"] and not d:
                d = await engine.state()
        except Exception:
            pass
        rec["evidence"].update({k: d.get(k) or [] for k in ("notifications", "messages", "errors")})
        rec["evidence"]["route"] = d.get("route")
        if full_snapshot or name == "dump":
            rec["evidence"]["snapshot"] = {k: d.get(k) for k in ("route", "table", "filters", "layer", "form")}
        reqs = [r for r in engine.since(checks_mark)
                if r["url"].startswith(("https://", "http://")) and r["method"] != "OPTIONS"]
        primary = []
        for spec in (condition, expect):
            if not isinstance(spec, dict):
                continue
            for key in ("response", "request"):
                if (key in spec and isinstance(spec[key], dict)
                        and all(isinstance(spec[key].get(k, ""), str) for k in ("method", "path", "path_exact"))):
                    try:
                        target = find_request(engine, spec[key], checks_mark)
                    except (TypeError, ValueError, AttributeError):
                        continue
                    if target and target not in primary:
                        primary.append(target)
        reqs = (primary + [r for r in reqs if r not in primary][-5:])[:5]
        if reqs:
            rec["evidence"]["requests"] = [
                {"status": r.get("status"), "method": r["method"], "url": r["url"].split("?", 1)[0][:160],
                 "post": (r.get("post") or "")[:300], "resp": (r.get("resp") or "")[:300],
                 "ms": r.get("ms"), "error": r.get("network_error")}
                for r in reqs
            ]

        # 写操作：记录 + 立即回滚 / 或交给 cleanup；ignore_writes 里声明的埋点类请求不算。
        writes = [w for w in engine.writes_since(write_cursor)
                  if not _ignored_write(w, scenario.get("ignore_writes"))]
        if not writes and name == "api" and "api" in rec["evidence"]:
            method = str(arg.get("method", "GET")).upper()
            if method not in ("GET", "HEAD", "OPTIONS"):
                writes = [{"method": method, "url": arg["path"], "status": res["status"]}]
        write_cursor = engine.mark()
        if writes:
            rec["wrote"] = [{"status": w.get("status"), "method": w["method"], "url": w["url"].split("?", 1)[0][:120]}
                            for w in writes]
            if not rec["ok"] and options.get("on_failure_verify"):
                try:
                    outcome = await readback(engine, options["on_failure_verify"])
                    rec["reconciliation"] = "mismatch" if outcome["fails"] else "matched"
                    rec["evidence"]["readback"] = outcome
                except (ValueError, OSError, RuntimeError, asyncio.TimeoutError):
                    rec["reconciliation"] = "unknown"
            rb = rollback
            if rb and (rec["ok"] or not journal):
                if journal:
                    journal.save(status="rollback")
                try:
                    rb_fails = await _run_sub(engine, render(rb if isinstance(rb, list) else [rb], variables),
                                              f"rollback#{i}")
                except ValueError as e:
                    rb_fails = [str(e)]
                write_cursor = engine.mark()
                rec["rolled_back"] = not rb_fails
                rec["fails"].extend(rb_fails)
                if rb_fails:
                    rec["ok"] = False
            elif scenario.get("cleanup"):
                rec["cleanup_pending"] = True
            else:
                rec["irreversible"] = True
                if not allow_irreversible:
                    rec["ok"] = False
                    rec["fails"].append("出现了未声明的写操作（无 rollback / 无 cleanup）")

        if not rec["ok"] and shots_dir:
            try:
                path = os.path.join(shots_dir, f"{i:02d}-FAIL.png")
                await engine.shot(path)
                rec["evidence"]["shot"] = path
            except Exception:
                pass
        if rec["ok"]:
            rec["level"] = level(step)
        if journal and rec["ok"]:
            journal.save(confirmed=i, in_flight=None, variables=variables, status="running")
        elif journal and journal.data["in_flight"] is not None:
            if journal.data["status"] != "rollback":
                rec["paused"] = True
                journal.save(status="paused")
        rec["ms"] = int((time.monotonic() - t0) * 1000)
        if name != "expect":
            prev_mark = mark
        results.append(rec)
        if verbose:
            mark_txt = "PASS" if rec["ok"] else "FAIL"
            print(f"[{i:02d}] {mark_txt} {name} {json.dumps(arg, ensure_ascii=False)[:80] if arg else ''}")
            for f in rec["fails"]:
                print(f"      ✗ {f}")
            if rec["evidence"].get("requests"):
                for r in rec["evidence"]["requests"]:
                    print(f"      → {r['status']} {r['method']} {r['url'][:100]}")
            for k in ("notifications", "errors"):
                if rec["evidence"].get(k):
                    print(f"      {k}: {rec['evidence'][k]}")
        if rec.get("paused"):
            return results
        if not rec["ok"] and (stop_on_fail or rec.get("irreversible") or condition is not None or journal
                              or rec.get("rolled_back") is False or rec.get("wrote")):
            break
    if stop_requested and stop_requested.is_set():
        results.append({"index": len(results) + 1, "action": "cancelled", "arg": None, "ok": False,
                        "fails": ["客户端已取消，停止执行后续步骤"], "ms": 0, "evidence": {}})
    # 前置守卫失败且尚未写入时，不触碰既有记录。恢复中的场景可能在上一轮已写入。
    needs_cleanup = (not scenario.get("mutates") or any(r.get("wrote") for r in results)
                     or journal and journal.resume or all(r["ok"] for r in results))
    if scenario.get("cleanup") and needs_cleanup:
        cleanup_at = time.monotonic()
        if journal:
            journal.save(status="cleanup")
        try:
            cf = await _run_sub(engine, render(scenario["cleanup"], variables), "cleanup")
            if not cf and scenario.get("verify_cleanup"):
                cf = (await readback(engine, render(scenario["verify_cleanup"], variables)))["fails"]
        except Exception as e:
            cf = [str(e)]
        results.append({"index": len(results) + 1, "action": "cleanup", "arg": None,
                        "ok": not cf, "fails": cf, "evidence": {},
                        "cleanup_verified": not cf and bool(scenario.get("verify_cleanup")),
                        "ms": int((time.monotonic() - cleanup_at) * 1000)})
        if verbose:
            print(f"[{len(results):02d}] {'PASS' if not cf else 'FAIL'} cleanup")
            for f in cf:
                print(f"      ✗ {f}")
    if journal:
        journal.save(status="passed" if all(r["ok"] for r in results) else "failed")
    return results


async def asyncio_sleep(s: float):
    import asyncio

    await asyncio.sleep(s)
