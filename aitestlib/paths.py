"""产物目录：站点命名空间 `.aitest/sites/<站点>/`。

未启用站点时产物仍在 `.aitest/`，老用法行为不变。带 `--site`、`AITEST_SITE`，
或 `.aitest/aitest.json` 里有 `default_site` / 登记的 origin 命中时，产物落到
`.aitest/sites/<站点>/`：两个网站的 pages.json、scenarios/、reports/ 不再混在一起。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlsplit

AITEST_DIR = ".aitest"
CONFIG_NAME = "aitest.json"
SITES_DIR = "sites"
SITE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


@dataclass(frozen=True)
class Site:
    name: str | None
    root: Path
    source: str


def artifacts_dir(project: str | os.PathLike = ".") -> Path:
    return Path(project).expanduser() / AITEST_DIR


def config_path(project: str | os.PathLike = ".") -> Path:
    return artifacts_dir(project) / CONFIG_NAME


def load_config(project: str | os.PathLike = ".") -> dict:
    try:
        data = json.loads(config_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(project: str | os.PathLike, config: dict) -> Path:
    path = config_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def site_table(config: dict) -> dict:
    table = config.get("sites")
    return table if isinstance(table, dict) else {}


def validate_name(name: str) -> str:
    """站点名直接做目录名，只允许小写字母、数字、点、横线。"""
    value = name.strip().lower() if isinstance(name, str) else ""
    if not value or not SITE_NAME.fullmatch(value):
        raise ValueError(f"站点名只能用 a-z、0-9、点、横线（{name!r} 不合法），例如 b2b-enterprise")
    return value


def origin_of(url: str | None) -> str | None:
    """取 URL 的 origin（scheme + host + 非默认端口），用来认站点。"""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname.lower()
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port and port != default else "")


def slug_from_origin(origin: str | None) -> str | None:
    """没登记过的 origin 给一个可读目录名，例如 enterprise-demo-example-com。"""
    host = (origin or "").split("://", 1)[-1].split(":", 1)[0]
    slug = re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-")[:48].strip("-")
    return slug or None


def _match_origin(table: dict, origin: str | None) -> str | None:
    if not origin:
        return None
    for name, entry in table.items():
        if isinstance(entry, dict) and origin_of(entry.get("origin")) == origin:
            try:
                return validate_name(name)
            except ValueError:
                continue
    return None


def resolve(project: str | os.PathLike = ".", *, site: str | None = None,
            origin: str | None = None, allow_mismatch: bool = False) -> Site:
    """按 显式站点 → 页面 origin 命中 → default_site → 旧布局 的顺序定产物根。"""
    config = load_config(project)
    table = site_table(config)
    base = artifacts_dir(project)
    origin = origin_of(origin)
    explicit = site or os.environ.get("AITEST_SITE") or None
    if explicit:
        name = validate_name(explicit)
        entry = table.get(name)
        registered = origin_of(entry.get("origin")) if isinstance(entry, dict) else None
        if registered and origin and origin != registered and not allow_mismatch:
            raise ValueError(
                f"当前页面是 {origin}，站点 {name} 登记的却是 {registered}；"
                f"确实要写进 {name} 就加 --allow-site-mismatch，或换成对应站点")
        return Site(name, base / SITES_DIR / name, "指定站点")
    matched = _match_origin(table, origin)
    if matched:
        return Site(matched, base / SITES_DIR / matched, "页面 origin 匹配")
    default = config.get("default_site")
    if isinstance(default, str) and default:
        name = validate_name(default)
        return Site(name, base / SITES_DIR / name, "aitest.json 的 default_site")
    return Site(None, base, "未启用站点，沿用 .aitest/")


def root(project: str | os.PathLike = ".", **kwargs) -> Path:
    return resolve(project, **kwargs).root


def display(site: Site) -> str:
    return f"{site.root}（{site.source}）"
