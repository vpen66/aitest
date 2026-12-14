"""场景检查点。只有确认后的步骤可以跳过，执行中断的动作必须核对。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}")


def render(value, variables: dict):
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if not isinstance(value, str):
        return value

    def get(key: str):
        if key not in variables:
            raise ValueError(f"缺少场景变量 {key}")
        return variables[key]

    match = _VARIABLE.fullmatch(value)
    if match:
        return get(match[1])
    return _VARIABLE.sub(lambda item: str(get(item[1])), value)


class Journal:
    def __init__(self, path: str, plan: dict, only: list[str] | None, resume: bool):
        self.path = Path(path)
        encoded = json.dumps([plan, only or []], sort_keys=True, ensure_ascii=False).encode()
        self.signature = hashlib.sha256(encoded).hexdigest()
        self.resume = resume
        self.data = {"signature": self.signature, "confirmed": 0, "in_flight": None,
                     "variables": {}, "origin": None, "status": "running"}

    def __enter__(self):
        # 锁住独立文件，避免原子替换检查点后锁落在旧文件上。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        self._lock = os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "r+b")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            self._lock.close()
            raise ValueError("该检查点正在被另一个执行器使用，或无法加锁") from e
        return self

    def __exit__(self, *_):
        self._lock.close()

    def open(self, url: str):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("带检查点的场景需要 HTTP(S) 页面")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if self.resume:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if self.data.get("signature") != self.signature or self.data.get("origin") != origin:
                raise ValueError("检查点对应的场景、选中块或站点已变化")
            if self.data.get("status") not in {"running", "paused", "passed", "failed", "cleanup", "rollback"}:
                raise ValueError("无法识别检查点状态")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["origin"] = origin
        # 使用独占创建，防止同名新运行覆盖待处理的检查点。
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            self._write(stream)

    def _write(self, stream):
        json.dump(self.data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())

    def save(self, **changes):
        self.data.update(changes)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=f".{self.path.name}.", delete=False) as stream:
            temp = Path(stream.name)
            try:
                self._write(stream)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)
