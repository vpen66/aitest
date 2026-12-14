"""Shared browser observations used by recording, exploration and API calls."""
from urllib.parse import urlsplit


def http_origin(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        return None
    port = parts.port
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    default = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def is_api_request(request: dict) -> bool:
    return request.get("resource_type") in ("XHR", "Fetch") and bool(http_origin(request["url"]))


def request_key(request: dict) -> tuple:
    url = request.get("url") or request["path"]
    return (request.get("origin") or http_origin(url), request["method"], urlsplit(url).path)
