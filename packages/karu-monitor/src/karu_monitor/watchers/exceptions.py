"""Exception watcher capturing reported errors with grouped stack frames."""

from __future__ import annotations

import traceback
from typing import Any

from karu.auth import user as current_user
from karu.web import Request

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_error"]

_MAX_FRAMES = 40


def _extract_frames(exc: BaseException) -> list[dict[str, Any]]:
    tb = exc.__traceback__
    if tb is None:
        return []
    extracted = traceback.extract_tb(tb)
    return [
        {
            "file": frame.filename,
            "line": frame.lineno,
            "function": frame.name,
            "code": frame.line or "",
        }
        for frame in extracted[-_MAX_FRAMES:]
    ]


def _user_id_of(request: Request) -> str | None:
    try:
        signed_in = current_user()
    except Exception:
        signed_in = None
    if signed_in is None:
        return None
    get_id = getattr(signed_in, "auth_id", None)
    if callable(get_id):
        val = get_id()
        return None if val is None else str(val)
    raw_id = getattr(signed_in, "id", None)
    return None if raw_id is None else str(raw_id)


def on_error(exc: BaseException, request: Request) -> None:
    """Capture a reported exception into the active batch."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return

    exc_type = f"{type(exc).__module__}.{type(exc).__qualname__}"
    short_name = type(exc).__name__
    frames = _extract_frames(exc)
    top = frames[-1] if frames else {"file": "", "line": 0, "function": ""}
    fhash = family_hash_of("exception", exc_type, str(top["file"]), str(top["line"]))
    message = str(exc)
    summary = f"{short_name}: {message}" if message else short_name
    uid = _user_id_of(request)
    if uid and batch.user_id is None:
        batch.user_id = uid

    tags = [f"exception:{short_name}"]
    if request.route_name:
        tags.append(f"route:{request.route_name}")

    batch.add(
        PendingEntry(
            type="exception",
            summary=summary[:500],
            status="error",
            family_hash=fhash,
            user_id=uid,
            tags=tags,
            is_error=True,
            content={
                "class": exc_type,
                "short_name": short_name,
                "message": message,
                "file": top["file"],
                "line": top["line"],
                "function": top["function"],
                "frames": frames,
                "method": request.method,
                "path": request.path,
                "route": request.route_name or "",
            },
        )
    )
