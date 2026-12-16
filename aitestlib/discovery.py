"""先从本机元数据定位 CDP，再验证端点及目标标签页。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from .cdp import LEGACY_ENDPOINT, CDPError, CDPPermissionError, CDPUnavailable, list_targets, page_targets, pick_target


_CHROMIUM = re.compile(r"(?:^|/)(?:Google Chrome(?: Beta| Canary| Dev)?|Chromium|Microsoft Edge(?: Beta| Dev)?|"
                       r"Brave Browser(?: Beta| Nightly)?|chrome|chromium(?:-browser)?|google-chrome(?:-stable)?|"
                       r"msedge|microsoft-edge(?:-stable)?|brave(?:-browser)?)$", re.IGNORECASE)
_DEBUG_PORT = re.compile(r"(?:^|\s)--remote-debugging-port(?:=|\s+)([0-9]{1,5})(?=\s|$)")
_PROFILE_ARG = re.compile(r"(?:^|\s)--user-data-dir(?:=|\s+)(.+?)(?=\s+(?:--|https?://)|$)")
_LEGACY_SOURCE = "旧版默认端口兜底"


def loopback_endpoint(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def active_port(profile: str | Path) -> int | None:
    """Chromium 在动态端口模式下把所选端口写在 profile 的第一行。"""
    try:
        with (Path(profile) / "DevToolsActivePort").open(encoding="utf-8") as f:
            port = int(f.readline(16))
        return port if 1 <= port <= 65535 else None
    except (OSError, ValueError):
        return None


def chromium_ports(*, headed_profile=None, headless_profile=None) -> list[int]:
    """macOS/Linux 上只枚举 Chromium 主进程声明的端口，不扫描监听端口。"""
    if os.name != "posix":
        return []
    try:
        result = subprocess.run(["ps", "-axo", "args="], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=1, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    selected = headless_profile if headless_profile is not None else headed_profile
    ports = []
    for line in result.stdout.splitlines():
        line = line.strip()
        exe = line.split(" --", 1)[0]
        if not _CHROMIUM.search(exe) or re.search(r"\s--type(?:=|\s)", line):
            continue
        profile = _PROFILE_ARG.search(line)
        if selected is not None:
            if not profile or bool(re.search(r'\s--headless(?:=|\s|$)', line)) != (headless_profile is not None):
                continue
            if Path(profile[1].strip().strip("\"'")).resolve() != Path(selected).resolve():
                continue
        if match := _DEBUG_PORT.search(line):
            port = int(match[1])
            if port == 0 and profile:
                path = os.path.expanduser(profile[1].strip().strip("\"'"))
                if os.path.isabs(path):
                    port = active_port(path) or 0
            if 1 <= port <= 65535 and port not in ports:
                ports.append(port)
    return ports


def _is_local(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    try:
        return urlsplit(url).hostname in {"127.0.0.1", "::1", "localhost"}
    except ValueError:
        return False


def endpoint_candidates(explicit: str | None, session: dict, profile: str) -> list[tuple[str, str]]:
    if explicit:
        return [(explicit.rstrip("/"), "--endpoint / AITEST_ENDPOINT")]

    candidates = {}
    if isinstance(cached := session.get("endpoint"), str) and _is_local(cached):
        candidates[cached.rstrip("/")] = "上次会话"
    if port := active_port(profile):
        candidates.setdefault(loopback_endpoint(port), "profile 的 DevToolsActivePort")
    for port in chromium_ports():
        candidates.setdefault(loopback_endpoint(port), "Chromium 进程")
    candidates.setdefault(LEGACY_ENDPOINT, _LEGACY_SOURCE)
    return list(candidates.items())


def resolve_browser(explicit: str | None, session: dict, profile: str, match: str | None = None,
                    *, require_page: bool = True) -> tuple[str, dict | None]:
    """命令行/环境端点固定。自动模式只连接发现的本机候选和旧端口兜底。"""
    candidates = endpoint_candidates(explicit, session, profile)
    if explicit:
        endpoint = candidates[0][0]
        if require_page:
            targets = list_targets(endpoint)
            return endpoint, _pick_cached(endpoint, targets, session, match)
        list_targets(endpoint)
        return endpoint, None

    running = []
    discovered = []
    for endpoint, source in candidates:
        if source == _LEGACY_SOURCE and discovered:
            break
        try:
            targets = list_targets(endpoint, timeout=1)
        except CDPPermissionError:
            raise
        except CDPError:
            continue
        targets = [t for t in targets if _is_local(t.get("webSocketDebuggerUrl", ""))]
        running.append(endpoint)
        if require_page and not page_targets(targets, match):
            continue
        if source == "Chromium 进程":
            discovered.append((endpoint, targets))
            continue
        return endpoint, _pick_cached(endpoint, targets, session, match) if require_page else None

    if len(discovered) == 1:
        endpoint, targets = discovered[0]
        return endpoint, _pick_cached(endpoint, targets, session, match) if require_page else None
    if discovered:
        endpoints = "、".join(endpoint for endpoint, _ in discovered)
        raise CDPError(f"多个 Chromium 调试端点符合条件（{endpoints}）。用 --endpoint 指定要接管的浏览器。")
    if running:
        raise CDPUnavailable(f"已连接 CDP（{'、'.join(running)}），未找到匹配的页面标签（match={match!r}）。"
                       "用 aitest open <url> 打开目标站点，或检查 --match。")
    attempted = "、".join(endpoint for endpoint, _ in candidates)
    raise CDPUnavailable(f"未找到可连接的 Chromium CDP 端点（已检查 {attempted}）。"
                   "先运行 aitest chrome，或用 --endpoint 指定已开启调试的端点。")


def _pick_cached(endpoint: str, targets: list[dict], session: dict, match: str | None) -> dict:
    if session.get("endpoint") == endpoint and match == session.get("match"):
        for target in page_targets(targets, match):
            if target.get("webSocketDebuggerUrl") == session.get("ws"):
                return target
    return pick_target(endpoint, match, targets=targets)
