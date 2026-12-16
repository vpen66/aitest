"""浏览器会话与产物目录。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from urllib.parse import urlsplit

from . import paths
from .cdp import DEFAULT_ENDPOINT, transport_error
from .discovery import resolve_browser
from .engine import Engine

HOME = os.environ.get("AITEST_HOME") or os.path.join(os.path.expanduser("~"), ".aitest")
SESSION = os.path.join(HOME, "session.json")
PROFILE = os.path.expanduser(os.environ.get("AITEST_PROFILE") or os.path.join(HOME, "chrome-profile"))
HEADLESS_PROFILE = os.path.expanduser(os.environ.get('AITEST_HEADLESS_PROFILE') or
                                      os.path.join(HOME,'chrome-profile-headless'))


def _active_profile(session: dict) -> str:
    """AITEST_PROFILE 显式指定时优先，让所有项目共用同一份登录态。"""
    return PROFILE if os.environ.get("AITEST_PROFILE") else (session.get("profile") or PROFILE)


def _use_utf8_io():
    """Windows 控制台/重定向默认用本地编码，中文与 ✓/✗/📷 会编码失败；统一成 UTF-8。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def _endpoint_port(endpoint: str = DEFAULT_ENDPOINT) -> int:
    """`aitest chrome` 的端口默认跟随 AITEST_ENDPOINT，避免起了 9333 却连 9222。"""
    try:
        return urlsplit(endpoint).port or 9222
    except ValueError:
        return 9222


def save_session(data: dict):
    try:
        os.makedirs(HOME, exist_ok=True)
        with open(SESSION, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError as e:
        # 会话文件只是缓存：只读 HOME / 沙箱下不该让整条命令失败
        print(f"warn: 会话缓存写不了（{e}）；设置 AITEST_HOME=<可写目录> 可消除", file=sys.stderr)


def load_session() -> dict | None:
    try:
        with open(SESSION, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


async def _connect(endpoint: str, target: dict) -> Engine:
    try:
        return await Engine(endpoint, target).open()
    except OSError as error:
        raise transport_error(endpoint, error) from None


async def _open(args) -> Engine:
    session = load_session() or {}
    match = args.match or session.get("match")
    endpoint, target = await asyncio.to_thread(resolve_browser, args.endpoint, session, _active_profile(session), match)
    eng = await _connect(endpoint, target)
    data = {"endpoint": endpoint, "match": match, "ws": target.get("webSocketDebuggerUrl"),
            "url": target.get("url"), "title": target.get("title")}
    if session.get("profile"):
        data["profile"] = session["profile"]
    if data != session:
        save_session(data)
    print(f"attached  {target.get('url', '')[:100]}  ({endpoint})", file=sys.stderr)
    return eng


_SITE_ANNOUNCED: set[str] = set()


def _artifact_root(args, eng=None, project="."):
    """按站点解析产物根；有接管页面时用它的 origin 认站点，写错站点直接拒绝。"""
    origin = paths.origin_of(eng.target.get("url")) if eng is not None else None
    try:
        site = paths.resolve(project, site=getattr(args, "site", None), origin=origin,
                             allow_mismatch=bool(getattr(args, "allow_site_mismatch", False)))
    except ValueError as error:
        print(f"✗ {error}", file=sys.stderr)
        raise SystemExit(2) from None
    if site.name and str(site.root) not in _SITE_ANNOUNCED:
        _SITE_ANNOUNCED.add(str(site.root))
        print(f"site      {site.name}  {paths.display(site)}", file=sys.stderr)
    return site.root
