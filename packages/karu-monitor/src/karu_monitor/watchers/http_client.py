"""Outgoing HTTP client watcher capturing ``HttpRequestFinished`` events."""

from __future__ import annotations

from karu.httpclient import HttpRequestFinished
from karu.log import scrub_value
from karu.log.scrubber import scrub_url

from karu_monitor.privacy import extra_secret_keys, family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_http_request_finished"]


def on_http_request_finished(event: HttpRequestFinished) -> None:
    """Record an outgoing HTTP call with scrubbed URL, hostname, status, and latency."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return

    keys = extra_secret_keys()
    safe_url = str(scrub_value(scrub_url(event.url), extra_secret_keys=keys))
    is_err = event.error is not None or (event.status is not None and event.status >= 500)
    status_str = str(event.status) if event.status is not None else "error"
    tags = [f"host:{event.host}", f"method:{event.method}"]
    if is_err:
        tags.append("error")

    batch.add(
        PendingEntry(
            type="http_client",
            summary=f"{event.method} {safe_url}"[:500],
            status=status_str,
            duration_ms=event.duration_ms,
            family_hash=family_hash_of("http_client", event.method, event.host),
            tags=tags,
            is_error=is_err,
            content={
                "method": event.method,
                "url": safe_url,
                "host": event.host,
                "status": event.status,
                "duration_ms": event.duration_ms,
                "error": event.error,
            },
        )
    )
