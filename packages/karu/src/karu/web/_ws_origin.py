"""WebSocket ``Origin`` check (Reverb's ``allowed_origins``): stop cross-site socket hijacking."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

__all__ = ["WS_ORIGIN_REASON", "allowed_ws_origins", "ws_origin_allowed"]

WS_ORIGIN_REASON = "websocket-origin-not-allowed"
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _netloc(scheme: str, host: str, port: int | None) -> str:
    host = host.lower().strip("[]")
    if port is None or port == _DEFAULT_PORTS.get(scheme):
        return host
    return f"{host}:{port}"


def _origin_key(origin: str) -> str | None:
    """``"https://App.test:443/"`` -> ``"https://app.test"``; None if not a web origin."""
    try:
        parts = urlsplit(origin.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return f"{parts.scheme}://{_netloc(parts.scheme, parts.hostname, port)}"


def allowed_ws_origins(app: Any) -> tuple[str, ...]:
    """Configured origins: BROADCAST_ALLOWED_ORIGINS, APP_URL, and explicit CORS_ALLOWED_ORIGINS."""
    cfg = getattr(app, "config", None)
    if cfg is None:
        return ()
    cors_origins = (
        item.strip()
        for item in getattr(getattr(cfg, "cors", None), "allowed_origins", ())
        if item and item.strip() and item.strip() != "*"
    )
    raw = [
        *getattr(getattr(cfg, "broadcast", None), "allowed_origins", ()),
        str(getattr(getattr(cfg, "app", None), "url", "") or ""),
        *cors_origins,
    ]
    return tuple(item.strip() for item in raw if item and item.strip())


def ws_origin_allowed(app: Any, origin: str | None, host: str, *, is_secure: bool) -> bool:
    """True when ``origin`` is absent (non-browser client), same-origin, or configured."""
    if origin is None:
        return True
    allowed = allowed_ws_origins(app)
    if "*" in allowed:
        return True
    key = _origin_key(origin)
    if key is None:
        return False
    scheme = "https" if is_secure else "http"
    try:
        req = urlsplit(f"{scheme}://{host}")
        same = req.hostname is not None and key == (
            f"{scheme}://{_netloc(scheme, req.hostname, req.port)}"
        )
    except ValueError:
        same = False
    return same or key in {_origin_key(item) for item in allowed}
