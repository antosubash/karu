"""Exception watcher capturing reported errors with grouped stack frames."""

from __future__ import annotations

import traceback
from typing import Any

from karu.web import Request

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import (
    PendingEntry,
    batch_for_request,
    current_user_id,
    ensure_batch,
    is_recording_paused,
)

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


def on_error(exc: BaseException, request: Request) -> None:
    """Capture a reported exception into the active request's batch."""
    if is_recording_paused():
        return
    bound = batch_for_request(request)
    if bound is not None:
        if bound.ignored or bound.flushed:
            return
        batch = bound
    else:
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
    uid = current_user_id()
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
