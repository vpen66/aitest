"""预览和删除被测项目里的可丢弃运行产物。"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import time


DEFAULT_RETENTION_DAYS = 7
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SCREENSHOT_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _local_stat(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def _local_dir(root: Path, path: Path) -> bool:
    relative = path.relative_to(root)
    for parent in (*reversed(relative.parents), relative):
        info = _local_stat(root / parent)
        if info is None or not stat.S_ISDIR(info.st_mode):
            return False
    return True


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class Artifact:
    path: Path
    info: os.stat_result

    def remove(self, root: Path) -> bool:
        if not _local_dir(root, self.path.parent):
            raise ValueError(f"清理目录已变更：{self.path.parent}")
        info = _local_stat(self.path)
        if info is None:
            return False
        if _signature(info) != _signature(self.info):
            raise ValueError(f"文件在清理过程中发生变更：{self.path}")
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True


def _walk_files(root: Path, start: Path):
    pending = [start]
    while pending:
        directory = pending.pop()
        if not _local_dir(root, directory):
            continue
        try:
            entries = list(directory.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        for path in entries:
            info = _local_stat(path)
            if info is None:
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                yield Artifact(path, info)


def artifact_roots(root: Path, site: str | None = None) -> list[Path]:
    """产物根：旧的扁平 .aitest/ 加上各站点 .aitest/sites/<站点>/。"""
    if site:
        name = site.strip().lower()
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise ValueError(f"站点名不合法：{site}")
        return [root / "sites" / name]
    bases = [root]
    sites_dir = root / "sites"
    if _local_dir(root, sites_dir):
        bases.extend(entry for entry in sorted(sites_dir.iterdir()) if _local_dir(root, entry))
    return bases


def plan_cleanup(root: Path, *, days: int, run_id: str | None, evidence: bool) -> list[Artifact]:
    if days < 0:
        raise ValueError("--older-than 须为非负整数")
    if run_id is not None and (not RUN_ID.fullmatch(run_id) or run_id.endswith(".")):
        raise ValueError("--run-id 须为单个运行编号，例如 20261119-102543-purchase-orders-readonly")

    run = run_id or ""
    locations = [(root / "shots" / run, SCREENSHOT_EXTENSIONS), (root / "tmp" / run, None)]
    reports = root / "reports"
    if evidence and _local_dir(root, reports):
        runs = [reports / run_id] if run_id else reports.iterdir()
        locations.extend((run / "evidence", None) for run in runs)

    cutoff = time.time_ns() - days * 86_400 * 1_000_000_000
    artifacts = [
        entry for directory, extensions in locations for entry in _walk_files(root, directory)
        if (extensions is None or entry.path.suffix.lower() in extensions)
        and (run_id is not None or entry.info.st_mtime_ns <= cutoff)
    ]
    return sorted(artifacts, key=lambda entry: entry.path)
