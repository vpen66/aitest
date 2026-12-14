"""跨平台浏览器定位与启动（只用标准库，不写死任何本机路径）。

`aitest chrome` 用它找到 Chrome / Chromium / Edge / Brave，并以独立 profile 启动。
覆盖顺序：--browser → AITEST_BROWSER → 系统常见安装位置 → PATH。

启动失败时保留 Chrome 自己的 stderr（`new_log_path`），从日志里认出
profile 不可写、残留 SingletonLock、子进程沙箱起不来、端口占用等情况，
而不是只等 15 秒后给一句“端口没起来”。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from .cdp import CDPPermissionError, transport_error
from .discovery import active_port, loopback_endpoint

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"

MAC_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)

WIN_RELATIVE = (
    ("Google", "Chrome", "Application", "chrome.exe"),
    ("Chromium", "Application", "chrome.exe"),
    ("Microsoft", "Edge", "Application", "msedge.exe"),
    ("BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
)

LINUX_NAMES = (
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser",
)

NOT_FOUND_HINT = """\
没找到 Chrome / Chromium / Edge / Brave。
  1) 装一个 Chromium 内核浏览器；或
  2) 用 --browser <可执行文件> 指定；或
  3) 设置环境变量 AITEST_BROWSER=<可执行文件>。
自己启动时也要带 --remote-debugging-port 和独立的 --user-data-dir。"""


class ProfileError(RuntimeError):
    """profile 目录不可用：权限、残留锁、或已有实例占用。"""


class BrowserLaunchError(RuntimeError):
    """浏览器启动失败；tail 是 Chrome 自己的日志，用来定位真实原因。"""

    def __init__(self, message: str, *, log_path: str | None = None, tail: str = ""):
        super().__init__(message)
        self.log_path = log_path
        self.tail = tail


def find_browser(explicit: str | None = None) -> str | None:
    """返回浏览器可执行文件路径；显式指定但不存在时直接报错，找不到时返回 None。"""
    want = explicit or os.environ.get("AITEST_BROWSER")
    if want:
        path = os.path.expanduser(os.path.expandvars(want))
        if not os.path.isfile(path):
            path = shutil.which(want)
        if path and os.path.isfile(path):
            return path
        raise RuntimeError(f"指定的浏览器不存在：{want}（检查 --browser / AITEST_BROWSER）")

    if MACOS:
        for path in MAC_PATHS:
            if os.path.isfile(path):
                return path
    elif WINDOWS:
        bases = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMW6432",
                                             "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for base in bases:
            if not base:
                continue
            for parts in WIN_RELATIVE:
                path = os.path.join(base, *parts)
                if os.path.isfile(path):
                    return path
    else:
        for name in LINUX_NAMES:
            path = shutil.which(name)
            if path:
                return path

    # 兜底：用户把浏览器加进了 PATH
    for name in ("google-chrome", "chrome", "chromium", "msedge", "microsoft-edge", "brave"):
        path = shutil.which(name)
        if path:
            return path
    return None


def build_command(exe: str, port: int = 9222, profile: str | None = None,
                  url: str | None = None, extra_args: tuple[str, ...] | list[str] = ()) -> list[str]:
    cmd = [exe, f"--remote-debugging-port={port}"]
    if profile:
        resolved = os.path.expanduser(os.path.expandvars(profile))
        cmd.append(f"--user-data-dir={os.path.abspath(resolved)}")
    cmd += ["--no-first-run", "--no-default-browser-check", "--remote-allow-origins=*",
            # 密码泄露提示是浏览器级气泡，会盖住页面并吞掉合成点击；测试 profile 直接关掉。
            "--disable-features=PasswordLeakDetection,AutofillServerCommunication",
            "--password-store=basic"]
    cmd += [arg for arg in extra_args if arg]
    if url:
        cmd.append(url)
    return cmd


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _profile_permission_error(profile: str, error: OSError) -> ProfileError:
    return ProfileError(
        f"profile 目录不可写：{profile}（{error}）\n"
        "  Chrome 需要在该目录写 SingletonLock 和缓存；agent 沙箱常会拒绝工作区外的写入。\n"
        "  处理：① 在宿主里对这条命令申请提权/放行（保留原登录态，别换 profile）；"
        "② 或让用户在普通终端先 aitest chrome、再 aitest attach；"
        "③ 确实要隔离登录态时才用 --profile 指到可写目录。")


def prepare_profile(profile: str) -> list[str]:
    """确保 profile 可写，并清掉上次崩溃留下的 SingletonLock。

    返回给用户看的处理说明；真正不可用时抛 ProfileError。
    """
    notes: list[str] = []
    try:
        os.makedirs(profile, exist_ok=True)
    except OSError as error:
        raise _profile_permission_error(profile, error) from None
    probe = os.path.join(profile, ".aitest-write-probe")
    try:
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("ok")
        os.unlink(probe)
    except OSError as error:
        raise _profile_permission_error(profile, error) from None

    # Windows 上 os.kill(pid, 0) 会真的结束进程，不做 PID 探测。
    if os.name != "posix":
        return notes
    lock = os.path.join(profile, "SingletonLock")
    try:
        target = os.readlink(lock)
    except OSError:
        return notes
    host, _, pid_text = target.rpartition("-")
    try:
        pid = int(pid_text)
    except ValueError:
        return notes
    if host != _hostname() or not pid:
        return notes
    if _pid_alive(pid):
        raise ProfileError(
            f"该 profile 已有浏览器在运行（pid {pid}）：{profile}\n"
            "  直接用 aitest attach 接管；要另起一个就换 --profile 或 --port，"
            "或先完全退出那个浏览器。")
    removed = []
    blocked: OSError | None = None
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.unlink(os.path.join(profile, name))
            removed.append(name)
        except FileNotFoundError:
            continue
        except OSError as error:
            blocked = error
    if removed:
        notes.append(f"已清理上次退出遗留的 {'、'.join(removed)}（pid {pid} 已退出）")
    if blocked is not None:
        raise ProfileError(
            f"profile 里有上次崩溃遗留的 SingletonLock（pid {pid} 已退出），但当前进程删不掉它（{blocked}）。\n"
            "  处理：用 --profile 换可写目录，或给这条命令更宽的文件权限后重试。")
    return notes


def new_log_path(home: str, attempt: int = 1) -> str:
    """给每次启动一份 Chrome 日志；AITEST_HOME 不可写时退回系统临时目录。"""
    name = f"chrome-{time.strftime('%Y%m%d-%H%M%S')}-{attempt}.log"
    for directory in (os.path.join(home, "logs"), os.path.join(tempfile.gettempdir(), "aitest-logs")):
        try:
            os.makedirs(directory, exist_ok=True)
            probe = os.path.join(directory, ".write-test")
            with open(probe, "w", encoding="utf-8") as handle:
                handle.write("ok")
            os.unlink(probe)
            return os.path.join(directory, name)
        except OSError:
            continue
    return os.path.join(tempfile.gettempdir(), name)


def read_tail(log_path: str | None, lines: int = 12) -> str:
    if not log_path:
        return ""
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 16384))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.strip().splitlines()[-lines:])


def diagnose(text: str) -> list[str]:
    """从 Chrome 自己的 stderr 里认出常见启动失败，给出可执行的处理建议。"""
    hints: list[str] = []

    def add(hint: str):
        if hint not in hints:
            hints.append(hint)

    if "sandbox initialization failed" in text or "GPU process isn't usable" in text:
        add("Chrome 子进程沙箱在当前宿主沙箱里起不来（GPU 随之崩溃）：加 --no-sandbox 启动")
    if "Failed to create a ProcessSingleton" in text or (
            "SingletonLock" in text and "Operation not permitted" in text):
        add("Chrome 写不了 profile 的 SingletonLock：目录不可写（agent 沙箱常见）——换 --profile 到可写目录，或给这条命令更宽的文件权限")
    if "Address already in use" in text or "bind() failed" in text:
        add("调试端口被占用：换 --port，或先退出占用该端口的浏览器")
    if "DevToolsActivePort" in text:
        add("浏览器没有写出 DevToolsActivePort：多半是启动即退出，看上面的 Chrome 日志")
    return hints


def needs_no_sandbox(text: str) -> bool:
    return "sandbox initialization failed" in text or "GPU process isn't usable" in text


def extra_args_from_env() -> list[str]:
    import shlex

    return shlex.split(os.environ.get("AITEST_CHROME_ARGS", ""))


def launch(cmd: list[str], log_path: str):
    """后台启动：把浏览器 stderr 写进日志，不混进 CLI 的 stdout。"""
    log = open(log_path, "ab")
    try:
        kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT}
        if WINDOWS:
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)
    finally:
        log.close()


def active_port_stamp(profile: str) -> tuple[int, int] | None:
    try:
        marker = (Path(profile) / "DevToolsActivePort").stat()
        return marker.st_ino, marker.st_mtime_ns
    except OSError:
        return None


def _exited(process, log_path: str | None) -> BrowserLaunchError:
    tail = read_tail(log_path)
    hints = diagnose(tail)
    suffix = ("\n  " + "\n  ".join(hints)) if hints else ""
    return BrowserLaunchError(
        f"Chrome 启动后立即退出（退出码 {process.returncode}）。{suffix}",
        log_path=log_path, tail=tail)


def wait_active_endpoint(profile: str, previous: tuple[int, int] | None, deadline: float,
                         process=None, log_path: str | None = None) -> str:
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise _exited(process, log_path)
        stamp = active_port_stamp(profile)
        if stamp is not None and stamp != previous and (port := active_port(profile)):
            return loopback_endpoint(port)
        time.sleep(0.1)
    raise BrowserLaunchError(
        f"未等到 Chrome 为 {profile} 写入新的 DevToolsActivePort。\n"
        "  若该 profile 已在运行，请直接用 aitest attach 接管。",
        log_path=log_path, tail=read_tail(log_path))


def wait_ready(endpoint: str, timeout: float = 15.0, process=None,
               log_path: str | None = None) -> dict:
    """轮询 /json/version 直到调试端口可用，返回版本信息。

    process 已退出时立刻报错（带 Chrome 日志），不再白等到超时。
    """
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise _exited(process, log_path)
        try:
            with urllib.request.urlopen(f"{endpoint}/json/version", timeout=1) as r:
                return json.load(r)
        except OSError as error:
            last = transport_error(endpoint, error)
            if isinstance(last, CDPPermissionError):
                raise last from None
        except ValueError as error:
            last = error
        time.sleep(0.3)
    tail = read_tail(log_path)
    hints = diagnose(tail)
    suffix = ("\n  " + "\n  ".join(hints)) if hints else ""
    raise BrowserLaunchError(
        f"{timeout:g}s 内没等到 CDP 端点 {endpoint}（{last}）。{suffix}",
        log_path=log_path, tail=tail)


def confirm_alive(process, endpoint: str, hold: float = 3.5, log_path: str | None = None) -> None:
    """握手成功后再守一小会：Chrome 的 GPU 崩溃通常几秒后才发生。"""
    deadline = time.monotonic() + hold
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise _exited(process, log_path)
        text = read_tail(log_path, lines=20)
        for marker in ("GPU process isn't usable", "Failed to create a ProcessSingleton"):
            if marker in text:
                raise BrowserLaunchError(
                    f"浏览器握手后仍在退出（日志出现 {marker}）。\n  "
                    + "\n  ".join(diagnose(text)),
                    log_path=log_path, tail=text)
        time.sleep(0.15)
    try:
        with urllib.request.urlopen(f"{endpoint}/json/version", timeout=1):
            pass
    except OSError as error:
        raise BrowserLaunchError(
            f"浏览器握手后调试端点又不可用了（{transport_error(endpoint, error)}）。",
            log_path=log_path, tail=read_tail(log_path)) from None


def render(cmd: list[str]) -> str:
    """把 argv 渲染成可复制到各系统终端的命令（含空格参数才加引号）。"""
    return " ".join(f'"{c}"' if " " in c else c for c in cmd)
