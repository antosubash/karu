"""WebSocket ``Origin`` check (Reverb's ``allowed_origins``): stop cross-site socket hijacking."""

from __future__ import annotations

from typing import Any

from karu._internal.hostpattern import parse_origin

__all__ = ["WS_ORIGIN_REASON", "allowed_ws_origins", "ws_origin_allowed"]

WS_ORIGIN_REASON = "websocket-origin-not-allowed"


def allowed_ws_origins(app: Any) -> tuple[str, ...]:
    """Configured origins: BROADCAST_ALLOWED_ORIGINS, APP_URL, and credentialed CORS origins."""
    cfg = getattr(app, "config", None)
    if cfg is None:
        return ()
    cors = getattr(cfg, "cors", None)
    cors_origins = (
        (
            stripped
            for item in getattr(cors, "allowed_origins", ())
            if item and (stripped := item.strip()) and stripped != "*"
        )
        if getattr(cors, "allow_credentials", False)
        else ()
    )
    raw = [
        *getattr(getattr(cfg, "broadcast", None), "allowed_origins", ()),
        str(getattr(getattr(cfg, "app", None), "url", "") or ""),
    ]
    return (*tuple(s for item in raw if item and (s := item.strip())), *cors_origins)


def ws_origin_allowed(app: Any, origin: str | None, host: str, *, is_secure: bool) -> bool:
    """True when ``origin`` is absent (non-browser client), same-origin, or configured."""
    if origin is None:
        return True
    allowed = allowed_ws_origins(app)
    if "*" in allowed:
        return True
    key = parse_origin(origin)
    if key is None:
        return False
    scheme = "https" if is_secure else "http"
    return key == parse_origin(f"{scheme}://{host}") or key in {
        parse_origin(item) for item in allowed
    }
