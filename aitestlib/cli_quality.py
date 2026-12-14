"""测试计划、报告和运行环境检查。"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

import yaml

from . import __version__, quality, suite
from .cli_session import _artifact_root, _open, load_session, _active_profile
from .components.registry import load_all
from .discovery import resolve_browser
from .history import load_plan, history, learn
from .inspection import compact, layout
from .strategies import from_snapshot
from .planning import preview


def fingerprint(path):
    if not path.is_file():
        return None
    digest = hashlib.sha256(path.read_bytes())
    for part in sorted((path.parent / "references").glob("*.md")):
        digest.update(part.name.encode())
        digest.update(part.read_bytes())
    return digest.hexdigest()[:16]


async def doctor(args, root):
    from .mcpsrv import VERSION, TOOLS

    installed = Path(
        args.skill or Path(os.getenv("CODEX_HOME", "~/.codex")).expanduser() / "skills/aitest/SKILL.md"
    )
    package_root = Path(__file__).resolve().parent.parent
    bundled = next(
        (
            p
            for p in (
                package_root / "SKILL.md",
                package_root / "share/aitest/SKILL.md",
                Path(sys.prefix) / "share/aitest/SKILL.md",
            )
            if p.is_file()
        ),
        None,
    )
    expected = fingerprint(bundled) if bundled else None
    actual = fingerprint(installed)
    result = {
        "version": __version__,
        "mcp_version": VERSION,
        "tools": [t["name"] for t in TOOLS],
        "bundled_skill": str(bundled) if bundled else None,
        "skill": str(installed),
        "skill_status": "missing"
        if not actual
        else "unknown"
        if not expected
        else "match"
        if actual == expected
        else "outdated",
        "site_root": str(root),
        "recipes": [r.name for r in load_all()],
        "browser": "unchecked",
        "scenarios": [p.name for k in ("scenarios", "workflows") for p in (root / k).glob("*.y*ml")],
    }
    if not args.offline:
        session = load_session() or {}
        try:
            endpoint, _ = await asyncio.to_thread(
                resolve_browser, args.endpoint, session, _active_profile(session), args.match
            )
            result["browser"] = endpoint
        except (RuntimeError, OSError) as exc:
            result["browser"] = str(exc)
    return result


def add_commands(sub):
    cmd = sub.add_parser("doctor", help="检查 CLI、MCP、Skill、浏览器和场景")
    cmd.add_argument("--skill", help="已安装的 SKILL.md")
    cmd.add_argument("--offline", action="store_true")
    cmd.set_defaults(func=dispatch)
    for name, help_text in [("plan", "离线展开测试计划"), ("execute", "执行测试计划并生成质量报告")]:
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("path")
        cmd.add_argument("--knowledge")
        if name == "execute":
            cmd.add_argument("--out")
            cmd.add_argument("--workers")
            cmd.add_argument("--model")
        cmd.set_defaults(func=dispatch)
    cmd = sub.add_parser("trend", help="对比运行历史及模型标签")
    cmd.add_argument("--reports")
    cmd.add_argument("--feature")
    cmd.set_defaults(func=dispatch)
    cmd = sub.add_parser("learn", help="从质量报告提取待确认缺陷模式")
    cmd.add_argument("report")
    cmd.add_argument("--out", required=True)
    cmd.set_defaults(func=dispatch)
    cmd = sub.add_parser("draft", help="只读提取当前页面的候选测试点")
    cmd.add_argument("--out", required=True)
    cmd.set_defaults(func=dispatch)
    cmd = sub.add_parser("layout", help="检查当前页面的溢出和遮挡风险")
    cmd.add_argument("--selector")
    cmd.set_defaults(func=dispatch)


async def dispatch(args):
    eng = None
    try:
        root = _artifact_root(args)
        if args.cmd == "doctor":
            result = await doctor(args, root)
        elif args.cmd == "trend":
            result = history(args.reports or root / "reports", args.feature)
        elif args.cmd in ("learn", "draft"):
            if args.cmd == "draft":
                eng = await _open(args)
                _artifact_root(args, eng)
                result = from_snapshot(compact(await eng.dump()))
            else:
                result = learn(json.loads(Path(args.report).read_text(encoding="utf-8")))
            target = Path(args.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as out:
                yaml.safe_dump(result, out, allow_unicode=True, sort_keys=False)
        elif args.cmd == "layout":
            eng = await _open(args)
            result = await layout(eng, **({"selector": args.selector} if args.selector else {}))
        else:
            plan = load_plan(args.path, knowledge=args.knowledge)
            result = preview(plan)
            if args.cmd == "execute":
                if not result["cases"]:
                    raise ValueError("没有可执行的测试点")
                workers = suite.load_workers(args.workers) if args.workers else None
                if not workers:
                    eng = await _open(args)
                    root = _artifact_root(args, eng)
                result = await quality.execute(
                    plan, eng, args.out or root / "reports", workers=workers, model=args.model
                )
                result = {k: v for k, v in result.items() if k != "cases"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(args.cmd == "execute" and result["status"] != "passed")
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, yaml.YAMLError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    finally:
        if eng:
            await eng.close()
