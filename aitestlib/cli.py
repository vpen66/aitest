"""命令行入口：attach / batch / dump / act / run / api / shot。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from .cdp import CDPError
from .cli_session import _artifact_root, _open, _use_utf8_io
from .cli_browser import same_page_url as same_page_url


def _scenario_paths(args) -> list[str]:
    """`--suite <目录>` 跑目录下全部场景（跳过 `_` 前缀的前置片段），否则只跑一个文件。"""
    if not args.suite:
        return [args.scenario] if args.scenario else []
    import glob

    return sorted(p for p in glob.glob(os.path.join(args.suite, "*"))
                  if p.endswith((".yaml", ".yml"))
                  and not os.path.basename(p).startswith("_"))


def _report_path(report: str, scenario_path: str, many: bool) -> str:
    """一次跑多个场景时，`--report` 当目录用，否则按场景名分开写，避免互相覆盖。"""
    if not many:
        return report
    stem = os.path.splitext(os.path.basename(scenario_path))[0]
    if report.endswith((".md", ".markdown")):
        return f"{os.path.splitext(report)[0]}.{stem}.md"
    return os.path.join(report, stem + ".md")


async def cmd_generate(args):
    from pathlib import Path

    from .rules import generate
    from .scenario import yaml

    try:
        paths = generate(Path(args.plan), Path(args.out))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    for path in paths:
        print(f"generated  {path}")
    return 0


async def _execute_case(args, eng, path, data, active_tags, many, *, worker=None, run_id=None):
    from pathlib import Path

    from . import scenario as sc

    why = sc.validate(data, allow_irreversible=args.allow_irreversible)
    if why:
        raise ValueError(why)
    stem = Path(path).stem
    label = f"[{worker.scope}] {stem}" if worker else stem
    print(f"scenario  {label + ' / ' if run_id else ''}{data.get('name', path)}")
    _, skipped = sc.select_steps(data.get("steps") or [], active_tags)
    t0 = time.monotonic()
    journal = sc.Journal(args.journal, data, active_tags, args.resume) if args.journal else None
    shots_dir = args.shots or data.get("shots_dir")
    default_shots = str(_artifact_root(args, eng) / "shots")
    if run_id:
        shots_dir = str(Path(shots_dir or default_shots) / run_id / stem)
        if worker:
            data = {**data, "vars": {**(data.get("vars") or {}), **worker.variables,
                                    "aitest_run_id": f"{run_id}-{stem}"}}
    elif args.suite and many and args.shots:
        shots_dir = os.path.join(args.shots, stem)
    shots_dir = shots_dir or default_shots
    res = await sc.run(eng, data, shots_dir=shots_dir, stop_on_fail=args.stop, verbose=worker is None,
                       journal=journal, allow_irreversible=args.allow_irreversible, only=active_tags)
    elapsed = time.monotonic() - t0
    notes = []
    used_now = {}
    for item in getattr(eng, "component_used", []):
        used_now[item["recipe"]] = used_now.get(item["recipe"], 0) + 1
    if used_now:
        notes.append("组件配方：" + "、".join(f"{name}×{count}" for name, count in used_now.items()))
    for miss in getattr(eng, "component_misses", [])[:3]:
        notes.append(f"组件 miss：{miss['kind']}「{miss['label']}」{miss.get('error', '')[:80]}")
    if getattr(eng, "component_misses", []):
        queue_dir = Path(_artifact_root(args, eng)) / "learn-queue"
        queue_dir.mkdir(parents=True, exist_ok=True)
        queue_path = queue_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}.json"
        try:
            page_url = await eng.ev("location.href")
        except Exception:
            page_url = ""
        queue_path.write_text(json.dumps({
            "scenario": data.get("name") or stem,
            "url": page_url,
            "misses": eng.component_misses,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"学习队列  {queue_path}")
    if args.report:
        report = sc.write_report(res, _report_path(args.report, path, many),
                                 data.get("name", ""), data.get("source"), skipped=skipped,
                                 only=active_tags, notes=notes)
        print(f"report    {report}")
    used_components = getattr(eng, "component_used", [])
    missed_components = getattr(eng, "component_misses", [])
    if used_components or missed_components:
        used: dict[str, int] = {}
        for item in used_components:
            used[item["recipe"]] = used.get(item["recipe"], 0) + 1
        if used:
            print("组件配方  " + "、".join(f"{name}×{count}" for name, count in used.items()))
        for miss in missed_components[:3]:
            print(f"! 组件 miss：{miss['kind']}「{miss['label']}」{miss.get('error', '')[:80]}")
    passed = sum(1 for r in res if r["ok"])
    paused = any(r.get("paused") for r in res)
    prefix = f"{label} · " if run_id else ""
    print(f"—— {prefix}{'暂停 · ' if paused else ''}{passed}/{len(res)} 通过 ({elapsed:.2f}s)")
    if worker:
        for result in res:
            if not result["ok"]:
                print(f"✗ {label} #{result['index']} {result['action']}：{'；'.join(result['fails'])}")
    if paused and args.journal:
        print(f"恢复：用同一场景和 --journal {args.journal} --resume")
    unsafe = any(r.get("irreversible") or not r["ok"] and
                 (r["action"] == "cleanup" or r.get("rolled_back") is False) for r in res)
    return (3 if paused else int(passed != len(res))), (unsafe or paused)


def _case_tags(data, only):
    from .scenario import tag_blocks

    tags = {tag for tag, _ in tag_blocks(data.get("steps") or [])}
    return [tag for tag in only if tag in tags]


async def _cmd_planned_suite(args, paths, only):
    """并行套件以未声明 parallel 的场景为串行边界，保留文件顺序。"""
    from itertools import groupby
    from pathlib import Path
    from uuid import uuid4

    from . import scenario as sc
    from . import suite

    workers = suite.load_workers(args.workers) if args.workers else []
    cases, matched = [], set()
    for path in paths:
        data = sc.load(path)
        if "parallel" in data and type(data["parallel"]) is not bool:
            raise ValueError(f"{path} 的 parallel 必须为布尔值")
        tags = _case_tags(data, only) if only else []
        if only and not tags:
            continue
        matched.update(tags)
        if data.get("parallel") and workers:
            suite.validate_parallel(data, path, workers)
        cases.append((path, data, tags))
    if missing := set(only) - matched:
        raise ValueError(f"选中场景中不存在的 tag：{'、'.join(sorted(missing))}")
    if args.list:
        for path, data, tags in cases:
            mode = "并行" if workers and data.get("parallel") else "串行"
            params = sc.parameter_names(data)
            print(f"{mode}  {path}" + (f"  tags={','.join(tags)}" if tags else "")
                  + (f"  parameters={','.join(params)}" if params else ""))
        return 0
    if not cases:
        return 0
    if len({Path(path).stem for path, _, _ in cases}) != len(cases):
        raise ValueError("套件场景的文件名去掉扩展名后必须互不相同")

    run_id = uuid4().hex[:12]
    print(f"suite  {run_id} · {len(cases)} 个场景")

    async def execute(case, engine, worker=None):
        path, data, tags = case
        return await _execute_case(args, engine, path, data, tags, True, worker=worker, run_id=run_id)

    exit_code = 0
    for parallel, group in groupby(cases, key=lambda case: bool(workers) and case[1].get("parallel") is True):
        group = list(group)
        if parallel:
            code, halted = await suite.run_parallel(group, workers, execute)
            exit_code = max(exit_code, code)
            if halted:
                print("✗ 停止后续批次，请核对 worker 身份或测试数据")
                return exit_code
            continue
        engine = await _open(args)
        try:
            for case in group:
                try:
                    code, retire = await execute(case, engine)
                    if retire:
                        return code or 1
                except (OSError, ValueError, sc.yaml.YAMLError) as exc:
                    print(f"✗ {case[0]}：{exc}")
                    code = 1
                if code == 3:
                    return code
                exit_code = max(exit_code, code)
        finally:
            await engine.close()
    return exit_code



async def cmd_run(args):
    from . import scenario as sc

    paths = _scenario_paths(args)
    if not paths:
        print("✗ 用法：aitest run <场景.yaml>  或  aitest run --suite <场景目录>")
        return 2
    if (args.resume and not args.journal) or (args.journal and args.suite):
        print("✗ --resume 需要 --journal，且检查点只适用于单场景")
        return 2
    if args.param and args.suite:
        print("✗ --param 适用于一次运行一个场景")
        return 2
    single = None
    if not args.suite:
        try:
            parameters = {}
            for assignment in args.param:
                key, sep, value = assignment.partition("=")
                if not sep or not key or key in parameters:
                    raise ValueError("--param 需要 NAME=VALUE，参数名不能重复")
                parameters[key] = value
            single = sc.bind_parameters(sc.load(paths[0]), parameters)
            if why := sc.validate(single, allow_irreversible=args.allow_irreversible):
                raise ValueError(why)
        except (OSError, ValueError, sc.yaml.YAMLError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 2
    only = [t.strip() for t in (args.only or "").split(",") if t.strip()]
    if args.changed is not None or args.workers or args.list:
        if not args.suite:
            print("✗ --changed、--workers 和 --list 需要 --suite")
            return 2
        if args.workers and args.allow_irreversible:
            print("✗ --workers 不能与 --allow-irreversible 同用")
            return 2
        try:
            if args.changed is not None:
                from .suite import changed_files, select_paths

                paths, reason = select_paths(paths, changed_files(args.changed))
                print(f"选测  {reason}")
                if not paths:
                    return 0
            return await _cmd_planned_suite(args, paths, only)
        except (OSError, ValueError, RuntimeError, sc.yaml.YAMLError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 2
    matched_tags = set()
    attach_at = time.monotonic()
    eng = await _open(args)
    print(f"CDP 连接 {(time.monotonic() - attach_at) * 1000:.0f}ms")
    exit_code = 0
    try:
        for path in paths:
            try:
                data = single if single is not None else sc.load(path)
                active_tags = only
                if args.suite and only:
                    active_tags = _case_tags(data, only)
                    if not active_tags:
                        continue
                    matched_tags.update(active_tags)
                code, retire = await _execute_case(args, eng, path, data, active_tags, len(paths) > 1)
                if retire and args.suite:
                    return code or 1
                if code == 3:
                    return code
                exit_code = max(exit_code, code)
            except (OSError, ValueError, sc.yaml.YAMLError) as e:
                print(f"✗ {path}：{e}")
                exit_code = 1
    finally:
        await eng.close()
    if args.suite and (missing := set(only) - matched_tags):
        print(f"✗ 套件中不存在的 tag：{'、'.join(sorted(missing))}")
        return 1
    return exit_code


async def cmd_replay_suite(args):
    """不经过模型，按 run_suite 固化的 JSON 套件直接回放。"""
    from pathlib import Path
    from .acceptance import Acceptance
    from .blackbox import Workspace
    from .flow import prepare_suite
    from .mcpsrv import Server
    from .web_semantics import http_origin

    path = Path(args.suite).expanduser().resolve()
    if (not path.is_file() or path.suffix != '.json' or path.parent.name != 'scenarios'
            or not (path.parents[1] / '.aitest-blackbox.json').is_file()):
        print('✗ 需要黑盒工作区 scenarios/*.json 中的固化套件', file=sys.stderr)
        return 2
    root = path.parents[1]
    rel = path.relative_to(root).as_posix()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError('固化套件版本不支持')
        prepared = prepare_suite(data.get('cases'), bool(args.allow_writes))
    except (OSError, ValueError, TypeError) as exc:
        print(f'✗ {exc}', file=sys.stderr)
        return 2
    eng = await _open(args)
    try:
        origin = http_origin(eng.target.get('url', ''))
        workspace = Workspace(root)
        if workspace.dynamic:
            workspace = workspace.bind(origin)
        elif workspace.origin != origin:
            raise ValueError(f'当前页面来源 {origin} 与套件工作区 {workspace.origin} 不一致')
        gate = Acceptance(workspace)
        workspace.acceptance = gate
        eng.acceptance = gate
        server = Server(lambda: eng, workspace=workspace)
        server.acceptance = gate
        server.engine = eng
        payload = {'path': rel, 'on_pause': args.on_pause,
                   'timeout_seconds': args.timeout_seconds, 'allow_writes': bool(args.allow_writes)}
        result = json.loads(await server.call('replay_suite', payload))
        report = server.report()
        print(json.dumps({
            'status': result.get('status'), 'cases_total': result.get('cases_total'),
            'cases_completed': result.get('cases_completed'),
            'assertions_total': result.get('assertions_total'),
            'assertions_passed': result.get('assertions_passed'),
            'replayed_from': rel, 'report': report.get('file'),
            'saved_suite': result.get('saved_suite'),
        }, ensure_ascii=False))
        return 0 if result.get('status') == 'completed' else 1
    finally:
        await eng.close()


# ---------------- 参数 ----------------
def build_parser():
    from .cli_parser import build_parser as parser
    return parser()


def _lift_global_flags(argv: list[str]) -> list[str]:
    """允许把 --endpoint/--match/--site 写在子命令后面（argparse 默认可识别不了）。"""
    out: list[str] = []
    lifted: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--allow-site-mismatch":
            lifted.append(a)
            i += 1
            continue
        if a in ("--endpoint", "--match", "--site") and i + 1 < len(argv):
            lifted += [a, argv[i + 1]]
            i += 2
            continue
        if a.startswith(("--endpoint=", "--match=", "--site=")):
            lifted.append(a)
            i += 1
            continue
        out.append(a)
        i += 1
    return lifted + out


def main():
    _use_utf8_io()
    args = build_parser().parse_args(_lift_global_flags(sys.argv[1:]))
    # MCP 必须先按显式启动参数选模式，不能让继承的环境变量关闭默认黑盒。
    if args.cmd != 'mcp-serve' and args.endpoint is None:
        args.endpoint = os.environ.get('AITEST_ENDPOINT') or None
    try:
        rc = asyncio.run(args.func(args))
    except CDPError as error:
        print(f"✗ {error}", file=sys.stderr)
        rc = 2
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
