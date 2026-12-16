"""浏览器、站点管理及单步命令。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from . import paths
from .cdp import DEFAULT_ENDPOINT, CDPError, list_targets, new_target, page_targets
from .discovery import endpoint_candidates, loopback_endpoint, resolve_browser
from .fixtures import fixture_image
from .report import format_dump
from .scenario import CONTROL_ACTIONS
from .cli_session import (HOME, PROFILE, HEADLESS_PROFILE, _active_profile, _connect, _endpoint_port, _open,
                          load_session, save_session)

# ---------------- 单条命令 ----------------
async def cmd_attach(args):
    eng = await _open(args)
    d = await eng.dump()
    print(format_dump(d))
    await eng.close()


async def cmd_dump(args):
    eng = await _open(args)
    d = await eng.dump()
    print(json.dumps(d, ensure_ascii=False, indent=1) if args.json else format_dump(d))
    await eng.close()


async def cmd_inspect_control(args):
    eng = await _open(args)
    try:
        if args.cmd == "find":
            result = await eng.find(args.query, limit=args.limit)
        elif args.cmd == "table":
            result = await eng.table(args.query, scope=args.scope, selector=args.selector, limit=args.limit)
        else:
            result = await eng.options(args.label, row=args.row, search=args.search, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await eng.close()


async def cmd_act(args):
    if args.action in CONTROL_ACTIONS or args.action == "component":
        from .ops import control_argument
        from .scenario import execute_action

        arg = (json.loads(args.text) if args.action == "component"
               else control_argument(args.action, args.text))
        if args.action == "hover" and isinstance(arg, str) and (args.role or args.row):
            arg = {"text": arg, "role": args.role, "row": args.row}
        eng = await _open(args)
        try:
            await execute_action(eng, args.action, arg)
            print(f"✓ {args.action}")
            return
        finally:
            await eng.close()
    eng = await _open(args)
    if args.action == "click":
        await eng.click(args.text, role=args.role, row=args.row)
    elif args.action == "fill":
        await eng.fill(args.text, args.value, row=args.row)
    elif args.action == "select":
        await eng.select(args.text, args.value, row=args.row, search=args.search)
    elif args.action == "goto":
        await eng.goto(args.text)
    await asyncio.sleep(args.settle)
    d = await eng.dump()
    print(format_dump(d))
    await eng.close()


def same_page_url(url: str, other: str) -> bool:
    """open 复用判断：忽略 #hash 和末尾斜杠。"""
    return url.split("#")[0].rstrip("/") == other.split("#")[0].rstrip("/")


async def cmd_open(args):
    """接管目标页：同 URL 的标签已开着就复用，否则新开。"""
    session = load_session() or {}
    endpoint, _ = resolve_browser(args.endpoint, session, _active_profile(session),
                                  require_page=False)
    target = next((t for t in page_targets(list_targets(endpoint))
                   if same_page_url(t.get("url") or "", args.url)), None)
    if target is None:
        target = new_target(endpoint, args.url)
    eng = await _connect(endpoint, target)
    try:
        await asyncio.sleep(args.settle)
        d = await eng.dump()
        print(format_dump(d))
        # 按站点记 match：站内跳转后不用每次重新 open（同站点多标签仍由 --match 区分）。
        scope = urlsplit(args.url)
        match_url = (f"{scope.scheme}://{scope.netloc}"
                     if scope.scheme in ("http", "https") else args.url.split("#")[0])
        save_session({**session, "endpoint": endpoint, "match": match_url,
                      "ws": target.get("webSocketDebuggerUrl"), "url": target.get("url"),
                      "title": target.get("title")})
    finally:
        await eng.close()


async def cmd_chrome(args):
    """定位并启动带调试端口的浏览器：跨平台，不依赖本机安装路径。"""
    from . import browser

    try:
        exe = browser.find_browser(args.browser)
    except RuntimeError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    if not exe:
        print(browser.NOT_FOUND_HINT, file=sys.stderr)
        return 2

    headless = getattr(args,'headless',False)
    selected = HEADLESS_PROFILE if headless else PROFILE
    env_name = 'AITEST_HEADLESS_PROFILE' if headless else 'AITEST_PROFILE'
    profile = os.path.abspath(os.path.expanduser(os.path.expandvars(args.profile or selected)))
    default_profile = os.path.abspath(os.path.join(HOME,'chrome-profile-headless' if headless else 'chrome-profile'))
    profile_source = '--profile' if args.profile else env_name if os.environ.get(env_name) else '默认'

    port = args.port if args.port is not None else _endpoint_port(args.endpoint or DEFAULT_ENDPOINT)
    if not 0 <= port <= 65535:
        print("✗ --port 需要 0 到 65535 的整数", file=sys.stderr)
        return 2
    extra = browser.extra_args_from_env()
    if headless:
        from .unattended import HEADLESS_ARGS
        extra.extend(HEADLESS_ARGS)
    if args.no_sandbox:
        extra.append("--no-sandbox")
    if args.disable_gpu:
        extra.append("--disable-gpu")

    if args.dry_run:
        print(browser.render(browser.build_command(exe, port, profile, args.url, extra)))
        return 0

    try:
        notes = browser.prepare_profile(profile)
    except browser.ProfileError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2

    print(f"browser  {exe}")
    print(f"profile  {profile}  ({profile_source})")
    if os.path.abspath(profile) != default_profile:
        print(f"warn     自定义 profile：默认是 {default_profile}，登录态不共用；"
              "除非明确要隔离登录态，否则对该命令提权后用默认 profile",
              file=sys.stderr)
    for note in notes:
        print(f"note     {note}")

    no_sandbox_used = "--no-sandbox" in extra
    attempt = 0
    while True:
        attempt += 1
        log_path = browser.new_log_path(HOME, attempt)
        marker = browser.active_port_stamp(profile) if port == 0 else None
        cmd = browser.build_command(exe, port, profile, args.url, extra)
        endpoint = loopback_endpoint(port) if port else None
        print(f"endpoint {endpoint or '由 Chromium 分配'}  （等待就绪…）")
        deadline = time.monotonic() + args.timeout
        try:
            process = browser.launch(cmd, log_path)
        except OSError as e:
            print(f"✗ 启动失败：{e}", file=sys.stderr)
            return 2
        try:
            if endpoint is None:
                endpoint = browser.wait_active_endpoint(profile, marker, deadline,
                                                        process, log_path)
            info = browser.wait_ready(endpoint, max(0, deadline - time.monotonic()),
                                      process, log_path)
            browser.confirm_alive(process, endpoint, log_path=log_path)
            break
        except browser.BrowserLaunchError as e:
            tail = e.tail or browser.read_tail(log_path)
            if not no_sandbox_used and attempt < 2 and browser.needs_no_sandbox(tail):
                print("warn     Chrome 的子进程沙箱在当前宿主沙箱里起不来；"
                      "自动加 --no-sandbox 重试一次（仅本地测试浏览器）", file=sys.stderr)
                extra.append("--no-sandbox")
                no_sandbox_used = True
                try:
                    process.kill()
                except OSError:
                    pass
                await asyncio.sleep(0.3)
                continue
            try:
                process.kill()
            except OSError:
                pass
            print(f"✗ {e}", file=sys.stderr)
            if no_sandbox_used and browser.needs_no_sandbox(tail):
                print("note     已加 --no-sandbox 仍失败：问题不在子进程沙箱，检查 Chrome 装包与文件权限",
                      file=sys.stderr)
            print(f"chrome 日志 {log_path}", file=sys.stderr)
            tail = browser.read_tail(log_path, lines=12)
            if tail:
                print(tail, file=sys.stderr)
            return 2
    session = load_session() or {}
    if session.get("endpoint") != endpoint:
        session = {}
    save_session({**session, "endpoint": endpoint, "profile": profile})
    print(f"ready    {info.get('Browser', '')}  ({endpoint})")
    print(f"log      {log_path}")
    print("接着：aitest open <url> 或 aitest attach")
    print(f"提示：把 AITEST_HOME={HOME} 固定下来（详见 aitest env），后续命令才共用这套登录态")
    return 0


async def cmd_env(args):
    """显示候选来源；离线模式不发任何 CDP 请求。"""
    session = load_session() or {}
    profile = _active_profile(session)
    print(f"AITEST_HOME      {HOME}")
    print(f"AITEST_PROFILE   {os.environ.get('AITEST_PROFILE') or '（未设置，profile 跟随 AITEST_HOME）'}")
    print(f"AITEST_HEADLESS_PROFILE  {HEADLESS_PROFILE}")
    print(f"AITEST_ENDPOINT  {args.endpoint or '自动发现'}")
    try:
        print(f"artifacts        {paths.display(paths.resolve(Path.cwd(), site=args.site))}")
    except ValueError as error:
        print(f"artifacts        ✗ {error}")
    print(f"profile          {profile}")
    print(f"session          {(session.get('url') or '（还没接管过）')[:100]}")
    if args.offline:
        for endpoint, source in endpoint_candidates(args.endpoint, session, profile):
            print(f"candidate        {endpoint}  ({source}，未联网验证)")
        return 0
    try:
        endpoint, _ = resolve_browser(args.endpoint, session, profile, args.match,
                                      require_page=bool(args.match))
    except CDPError as error:
        print(f"browser          {error}", file=sys.stderr)
        return 2
    print(f"browser          {endpoint}  (CDP 可访问)")
    return 0


async def cmd_api(args):
    eng = await _open(args)
    # 先拿一次页面，确保抓到过接口以便推断 origin
    await eng.dump()
    body = json.loads(args.body) if args.body else None
    res = await eng.api(args.method, args.path, body, args.base)
    print(f"{res['status']} {args.method.upper()} {args.path}")
    if getattr(args, "full", False):
        print(res["body"])
    else:
        text = res["body"]
        if len(text) <= 2000:
            print(text)
        else:
            from .ops import emit_long

            emit_long(text, 2000)
    await eng.close()


async def cmd_shot(args):
    eng = await _open(args)
    path = args.out or args.path
    path = await eng.shot(path, selector=args.selector)
    print(path + (f"  ({args.selector})" if args.selector else ""))
    await eng.close()


async def cmd_fixture_image(args):
    try:
        result = fixture_image(format=args.format, width=args.width, height=args.height)
    except (ValueError, OSError, ImportError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    print(result["path"])


async def cmd_clean(args):
    from pathlib import Path

    from .cleanup import artifact_roots, plan_cleanup

    try:
        project = Path(args.project).expanduser().resolve(strict=True)
        if not project.is_dir():
            raise ValueError(f"项目路径不是目录：{project}")
        root = project / ".aitest"
        bases = artifact_roots(root, site=getattr(args, "site", None))
        artifacts = [artifact for base in bases
                     for artifact in plan_cleanup(base, days=args.older_than, run_id=args.run_id,
                                                  evidence=args.include_evidence)]
    except (OSError, ValueError, RuntimeError) as error:
        print(f"✗ {error}", file=sys.stderr)
        return 1

    if not artifacts:
        print(f"没有符合条件的文件：{'、'.join(str(base) for base in bases)}")
        return 0
    handled, size, errors = 0, 0, 0
    for artifact in artifacts:
        if args.apply:
            try:
                if not artifact.remove(root):
                    continue
            except (OSError, ValueError) as error:
                print(f"✗ {error}", file=sys.stderr)
                errors += 1
                continue
        print(f"{'已删除' if args.apply else '可清理'} {artifact.path} ({artifact.info.st_size:,} B)")
        handled += 1
        size += artifact.info.st_size
    print(f"{'已删除' if args.apply else '预览'} {handled:,} 个文件，共 {size:,} B")
    return 1 if errors else 0


# ---------------- 站点 ----------------
SITE_MIGRATE_ENTRIES = ("pages.json", "scenarios", "discovery", "contract", "probe", "reports",
                        "shots", "tmp", "journals", "fixtures", "generated", "workflows")


def _legacy_entries(base: Path) -> list[Path]:
    """旧扁平布局里已经存在的产物项。"""
    return [base / name for name in SITE_MIGRATE_ENTRIES if (base / name).exists()]


def _count_files(path: Path, limit: int = 20000) -> int:
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                total += 1
                if total >= limit:
                    return total
    except OSError:
        return total
    return total


async def cmd_site(args):
    project = Path(args.project)
    base = paths.artifacts_dir(project)
    config = paths.load_config(project)
    table = paths.site_table(config)
    default = config.get("default_site")

    if args.action == "list":
        on_disk = {}
        if (base / paths.SITES_DIR).is_dir():
            for entry in sorted((base / paths.SITES_DIR).iterdir()):
                if entry.is_dir():
                    on_disk[entry.name] = entry
        for name in dict.fromkeys([*table, *on_disk]):
            entry = table.get(name) if isinstance(table.get(name), dict) else {}
            directory = on_disk.get(name) or base / paths.SITES_DIR / name
            mark = "  默认" if name == default else ""
            print(f"{name:<24} {entry.get('origin') or '（未登记 origin）':<40}"
                  f" {_count_files(directory):>6} 个文件{mark}")
        if not table and not on_disk:
            print(f"还没有站点：{base / paths.SITES_DIR}")
        legacy = _legacy_entries(base)
        if legacy:
            print(f"旧布局 {base} 还有 {len(legacy)} 项：{'、'.join(p.name for p in legacy)}")
            print("搬进站点：aitest site migrate <站点名> [--apply]")
        return 0

    if args.action == "current":
        site = paths.resolve(project, site=args.site, allow_mismatch=True)
        print(site.root)
        print(f"来源：{site.source}", file=sys.stderr)
        return 0

    if args.action in ("add", "use", "migrate"):
        if not args.name:
            print(f"✗ 用法：aitest site {args.action} <站点名>", file=sys.stderr)
            return 2
        try:
            name = paths.validate_name(args.name)
        except ValueError as error:
            print(f"✗ {error}", file=sys.stderr)
            return 2
    else:
        print(f"✗ 未知动作：{args.action}", file=sys.stderr)
        return 2

    if args.action == "add":
        entry = dict(table.get(name) or {})
        if args.origin:
            entry["origin"] = paths.origin_of(args.origin) or args.origin
        table[name] = entry
        config["sites"] = table
        path = paths.save_config(project, config)
        print(f"✓ {name}  {entry.get('origin') or '（未登记 origin）'}  → {path}")
        print(f"提示：aitest site use {name} 设为默认站点")
        return 0

    if args.action == "use":
        if name not in table and not (base / paths.SITES_DIR / name).is_dir():
            print(f"✗ 还没登记 {name}；先 aitest site add {name} --origin https://...", file=sys.stderr)
            return 2
        config["default_site"] = name
        path = paths.save_config(project, config)
        print(f"✓ 默认站点 {name}  → {path}")
        return 0

    target = base / paths.SITES_DIR / name
    entries = _legacy_entries(base)
    if not entries:
        print(f"{base} 没有可迁移的旧产物")
        return 0
    import shutil

    for entry in entries:
        destination = target / entry.name
        if destination.exists():
            print(f"跳过 {entry.name}：{destination} 已存在")
            continue
        print(f"{'迁移' if args.apply else '可迁移'} {entry} → {destination}")
        if args.apply:
            target.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(destination))
    if not args.apply:
        print("预览完成；确认后加 --apply")
        return 0
    if name not in table:
        table[name] = {}
        config["sites"] = table
    paths.save_config(project, config)
    print(f"✓ 已迁移到 {target}")
    return 0
