"""批处理、探索和组件学习命令。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time

from .cli_session import _artifact_root, _open

# ---------------- 批量（快的来源） ----------------
BATCH_HELP = """\
batch 从 --file 或 stdin 读多行命令，一次连接连续执行：
  dump
  goto #/order-review
  click 新增
  find 企业
  options 企业
  select 企业 示例企业
  table 示例企业
  paginate next
  network {"method":"GET","status":200}
  fill 修改原因 预发自测
  submit
  expect notification 已保存
  api PUT /api/v1/orders/2 {"status":"PAID"}
  shot step1
  expect {"rows":0}
  files <path>        # 读取并执行一个场景 yaml
  sleep 1.2
"""


async def cmd_batch(args):
    from .ops import run_lines

    try:
        lines = (args.file.read_text(encoding="utf-8-sig") if args.file else sys.stdin.read()).splitlines()
    except (OSError, UnicodeError) as error:
        print(f"✗ 无法读取 batch 文件：{error}", file=sys.stderr)
        return 2
    if not any(line.strip() and not line.lstrip().startswith("#") for line in lines):
        print("✗ batch 没有命令；用 --file <路径> 或从 stdin 提供命令。", file=sys.stderr)
        return 2
    eng = await _open(args)
    try:
        res = await run_lines(eng, lines, keep_going=args.keep_going,
                              allow_irreversible=args.allow_irreversible)
        if res["errors"]:
            print(f"—— {len(res['errors'])} 条命令失败")
        if res["writes"]:
            print("写请求：" + ", ".join(f"{w['method']} {w['url'][:70]}" for w in res["writes"]))
        from .report import format_state

        try:
            print(f"· {format_state(await eng.state())}")
        except Exception:
            pass
        return 1 if res["errors"] else 0
    finally:
        await eng.close()


async def cmd_record(args):
    from .record import Recorder

    eng = await _open(args)
    out = str(args.out or _artifact_root(args, eng))
    rc = Recorder(eng, out, args.feature)
    await rc.install()
    print(f"recording → {out}   现在去页面上点一遍，Ctrl+C 结束")
    end = time.time() + args.seconds if args.seconds else None
    last_report = 0.0
    try:
        while True:
            prof = await rc.tick()
            rc.observe(prof)
            now = time.time()
            if now - last_report > 3:
                last_report = now
                print(f"  … 步骤 {len(rc.steps)} / 路由 {len(rc.routes)} / 接口 {len(eng.requests)}", flush=True)
            if end and now > end:
                break
            await asyncio.sleep(0.4)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    await rc.stop()
    rc.drain()
    pages, scenario = rc.write()
    print(f"pages    {pages}")
    print(f"scenario {scenario}")
    await eng.close()


async def cmd_probe(args):
    from .probe import run as probe_run, DEFAULT_VALUES

    if not args.dry_run and not args.submit:
        raise ValueError("探测提交需要 --submit 指定实际控件名称")
    if not (args.matrix or args.dry_run or args.field):
        raise ValueError("请指定 --field 或 --matrix")
    eng = await _open(args)
    try:
        if args.matrix or args.dry_run:
            from .probe import matrix as probe_matrix

            path, cases = await probe_matrix(eng, args.open, args.feature,
                                             args.out_dir or str(_artifact_root(args, eng) / "probe"),
                                             route=args.route or "", dry_run=args.dry_run, submit=args.submit)
            if path:
                print(f"scenario  {path}   用例 {len(cases)}")
            return
        values = args.values.split(",") if args.values is not None else DEFAULT_VALUES
        print(f"probe 字段「{args.field}」  候选值 {values}")
        res = await probe_run(eng, args.field, values, args.open, args.submit)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
            print(f"结果 {args.out}")
    finally:
        await eng.close()


async def cmd_contract(args):
    from .contract import write

    j, y = write(args.repo, args.out or str(_artifact_root(args) / "contract"),
                 args.filter, args.max_per_domain, args.pages)
    print(f"rules     {j}")
    print(f"scenario  {y}")
    print("提示：路径/请求体是 TODO；负向用例不写数据，正向用例必须配 rollback。")


async def cmd_explore(args):
    from .explore import explore

    if args.menu and (args.current or args.open_action is not None):
        print("✗ --menu 不能和 --current 或 --open-action 一起用", file=sys.stderr)
        return 2
    if args.close_action is not None and args.open_action is None:
        print("✗ --close-action 需要同时指定 --open-action", file=sys.stderr)
        return 2
    eng = await _open(args)
    try:
        await explore(eng, str(args.out or _artifact_root(args, eng)), args.feature, args.deep,
                      args.max_pages, reuse=args.reuse, menu=args.menu, current=args.current,
                      open_action=args.open_action, close_action=args.close_action)
    except ValueError as error:
        print(f"✗ {error}", file=sys.stderr)
        return 2
    finally:
        await eng.close()


async def cmd_suggest(args):
    from . import scenario as sc
    from . import suggest as sg

    eng = await _open(args)
    data = sc.load(args.scenario)
    out = args.out or os.path.splitext(args.scenario)[0] + ".suggested.yaml"
    path = await sg.run(eng, data, out, allow_irreversible=args.allow_irreversible)
    print(f"suggested {path}")
    print("提示：带 [auto] 的只防回归；业务正确性请从契约补语义断言。")
    await eng.close()


async def cmd_mcp(args):
    from .mcpsrv import serve
    from .mcp_policy import Policy

    workspace = None
    try:
        if args.blackbox_root and args.mode=='standard':
            raise ValueError('--blackbox-root 与 --mode standard 不能一起使用')
        # 保留显式指定旧接管目标、脚本策略和托管站点的启动方式。
        legacy = args.endpoint or args.match or args.auto_start_url or args.policy or args.allow_js
        if not args.blackbox_root and (args.mode=='blackbox' or (not args.mode and not legacy)):
            from .blackbox import Workspace
            if args.headless:
                raise ValueError('动态工作区请在 browser_open 中指定 headless=true')
            if args.allow_js or args.policy=='debug' or args.endpoint or args.match or args.auto_start_url:
                raise ValueError('动态黑盒使用 browser_open 选站，不能指定外部接管目标或调试脚本')
            args.endpoint = os.getenv('AITEST_ENDPOINT') or None  # 仅显式普通测试接管时使用
            await serve(lambda: _open(args), workspace=Workspace.default(), site=args.site,
                        switchable=args.mode is None)
            return 0
        args.endpoint = args.endpoint or os.getenv('AITEST_ENDPOINT') or None
        args.policy = args.policy or os.getenv('AITEST_MCP_POLICY') or 'standard'
        args.auto_start_url = args.auto_start_url or os.getenv('AITEST_AUTO_START_URL')
        if args.blackbox_root:
            from .blackbox import Workspace, target_origin
            workspace = Workspace(args.blackbox_root)
            if args.allow_js or args.policy == 'debug':
                raise ValueError('黑盒会话禁止调试脚本')
            if workspace.dynamic:
                if args.auto_start_url or args.endpoint or args.match or args.headless:
                    raise ValueError('动态工作区由 browser_open 选站，不能同时指定启动地址、端点或标签页')
                await serve(None, workspace=workspace)
                return 0
            from .acceptance import Acceptance
            workspace.acceptance = Acceptance(workspace)
            args.auto_start_url = args.auto_start_url or workspace.url
            if target_origin(args.auto_start_url) != workspace.origin:
                raise ValueError('启动地址必须与工作区授权来源一致')
        policy = Policy('strict' if workspace else args.policy, args.allow_js)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.auto_start_url:
        from .unattended import ManagedChrome
        if args.endpoint or args.match:
            print('自动启动使用独立浏览器，不能同时指定 endpoint 或 match', file=sys.stderr)
            return 2
        try:
            managed = ManagedChrome(args.auto_start_url, acceptance=workspace.acceptance if workspace else None,
                                    headless=args.headless)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            await serve(managed.open, policy=policy, site=args.site, workspace=workspace)
        finally:
            await managed.close()
        return 0
    if args.headless:
        print('接管已有浏览器不能改变显示模式',file=sys.stderr)
        return 2
    await serve(lambda: _open(args), policy=policy, site=args.site)


async def cmd_inspect_component(args):
    from .components import lab

    eng = await _open(args)
    try:
        expr = await lab.control_expr(eng, label=args.target, selector=args.selector)
        data = await lab.inspect(eng, expr)
        if not data:
            print("✗ 没找到控件；给 --selector 或换一个文案")
            return 2
        data["matches"] = lab.rank(data.get("chain"))
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=1))
        else:
            print(f"控件  {data['structure']['tag']}  role={data['structure']['role'] or '-'}")
            print(f"类名  {' '.join(data['structure']['classes'][:6])}")
            print(f"根    {data['root']['tag']}.{' '.join(data['root']['classes'][:6])}")
            print(f"当前值 {data['value']}")
            if data["matches"]:
                for item in data["matches"][:3]:
                    print(f"配方  {item['recipe']}  匹配度={item['score']}")
            else:
                print("配方  （没有命中；可用 `aitest lab --draft` 生成草案）")
        return 0
    finally:
        await eng.close()


async def cmd_lab(args):
    from .components import lab

    eng = await _open(args)
    try:
        if args.url:
            await eng.goto(args.url)
        if args.learn:
            if not args.url:
                print("✗ --learn 需要 --url")
                return 2
            components = [item.strip() for item in args.component.split(",") if item.strip()]
            rows = await lab.learn(eng, url=args.url, components=components, limit=args.limit,
                                   out_dir=args.out or "", library=args.library)
            report = lab.learn_report(rows, args.url)
            if args.out:
                Path(args.out).mkdir(parents=True, exist_ok=True)
                path = Path(args.out) / "learn-report.md"
                path.write_text(report, encoding="utf-8")
                print(f"报告      {path}")
            print(report)
            return 0 if all(row["ok"] for row in rows) else 1
        expr = await lab.control_expr(eng, label=args.label, selector=args.selector,
                                      kind="select" if args.component in ("select", "tree-select") else "input")
        data = await lab.inspect(eng, expr)
        if not data:
            print("✗ 没定位到控件")
            return 2
        if args.draft:
            # 用"组件根"而不是输入框生成草案，否则 root.closest 会指到 input 上
            recipe = lab.draft(args.component, args.library, data["root"] or data["structure"], args.url or "")
            text = lab.to_yaml(recipe)
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8")
                print(f"草案  {args.out}")
            else:
                print(text)
            return 0
        recipe = lab.by_name(args.component) if "/" in args.component else None
        if recipe is None:
            recipes = lab.rank(data.get("chain"))
            names = "、".join(item["recipe"] for item in recipes[:3]) or "无"
            print(f"✗ 没有名为「{args.component}」的配方；可尝试：{names}")
            return 2
        value = args.value or ""
        result = await lab.verify(eng, recipe, expr, value=value, label=args.label or "")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except RuntimeError as exc:
        print(f"✗ {exc}")
        return 1
    finally:
        await eng.close()


async def cmd_live(args):
    """输出初始状态和后续 JSONL 事件，或执行短计划。"""
    import yaml
    from .executor import execute_until

    eng = None
    try:
        plan = yaml.safe_load(args.file.read_text(encoding='utf-8-sig')) if args.file else None
        if args.file and (not isinstance(plan, dict) or plan.keys() != {'actions'}):
            raise ValueError('计划文件需要且只接受 actions 字段')
        if not 0 <= args.seconds <= 86400:
            raise ValueError('seconds 需要 0–86400 秒')
        eng = await _open(args)
        if args.vision:
            await eng.vision.start(eng.conn)
        if plan:
            result = await execute_until(eng, plan['actions'], args.allow_writes)
            print(json.dumps(result, ensure_ascii=False))
            return int(result['status'] != 'completed')
        await eng.live_sync()
        state = await eng.live.read()
        visual = eng.live.visual or {}
        print(json.dumps(state, ensure_ascii=False), flush=True)
        deadline = time.monotonic() + args.seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if eng.conn.closed:
                raise RuntimeError('浏览器连接已关闭')
            state = await eng.live.read(state['cursor'], min(1000, max(1, int(remaining * 1000))),
                                        visual_since=visual if args.vision else None)
            visual = eng.live.visual or visual
            if state.get('events') or state.get('reset') or state.get('visual'):
                print(json.dumps(state, ensure_ascii=False), flush=True)
    except (ValueError, RuntimeError, OSError, yaml.YAMLError) as exc:
        print(f'✗ {exc}', file=sys.stderr)
        return 2
    finally:
        if eng:
            await eng.close()
