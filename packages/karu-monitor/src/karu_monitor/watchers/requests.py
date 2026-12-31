"""HTTP request watcher middleware."""

from __future__ import annotations

import fnmatch
import time
from collections.abc import Awaitable, Callable

from karu import services_of
from karu.auth import user as current_user
from karu.web import Request, Response

from karu_monitor.privacy import family_hash_of, scrub_headers_for_monitor
from karu_monitor.recorder import (
    BatchBuffer,
    PendingEntry,
    end_batch,
    flush_batch,
    is_recording_paused,
    recording_paused,
    start_batch,
)
from karu_monitor.settings import MonitorConfig, read_runtime_settings

__all__ = ["MonitorRequestsMiddleware"]

_VENDOR_PREFIX = "/vendor/monitor"


def _is_own_path(path: str, base_path: str) -> bool:
    if path == _VENDOR_PREFIX or path.startswith(f"{_VENDOR_PREFIX}/"):
        return True
    if not base_path:
        return False
    return path == base_path or path.startswith(f"{base_path}/")


def _matches_ignored(path: str, patterns: tuple[str, ...]) -> bool:
    for pattern in patterns:
        if "*" in pattern or "?" in pattern:
            if fnmatch.fnmatch(path, pattern):
                return True
        elif path == pattern or path.startswith(f"{pattern.rstrip('/')}/"):
            return True
    return False


def _current_user_id() -> str | None:
    try:
        signed_in = current_user()
    except Exception:
        return None
    if signed_in is None:
        return None
    get_id = getattr(signed_in, "auth_id", None)
    if callable(get_id):
        val = get_id()
        return None if val is None else str(val)
    raw_id = getattr(signed_in, "id", None)
    return None if raw_id is None else str(raw_id)


class MonitorRequestsMiddleware:
    """Global middleware that opens a monitor batch and records each HTTP request."""

    async def handle(
        self,
        request: Request,
        next_handler: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if is_recording_paused():
            return await next_handler(request)

        cfg = services_of(MonitorConfig)
        if not cfg.enabled or _is_own_path(request.path, cfg.path):
            batch, token = start_batch(ignored=True)
            try:
                return await next_handler(request)
            finally:
                end_batch(token)

        batch, token = start_batch(ignored=False)
        started = time.perf_counter()
        response: Response | None = None
        raised: BaseException | None = None
        try:
            response = await next_handler(request)
            return response
        except BaseException as exc:
            raised = exc
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
            self._finalize(request, batch, token, response, raised, duration_ms)

    def _finalize(
        self,
        request: Request,
        batch: BatchBuffer,
        token: object,
        response: Response | None,
        raised: BaseException | None,
        duration_ms: float,
    ) -> None:
        uid = _current_user_id()
        if uid:
            batch.user_id = uid
        status_code = response.status if response is not None else 500
        route_name = request.route_name or ""
        tags = [f"method:{request.method}", f"status:{status_code}"]
        if route_name:
            tags.append(f"route:{route_name}")
        if status_code >= 500:
            tags.append("error")
        elif status_code >= 400:
            tags.append("client-error")

        fhash = family_hash_of("request", request.method, route_name or request.path)
        query_params = dict(request.query_params.multi_items())
        headers = scrub_headers_for_monitor(dict(request.headers))
        response_headers = (
            scrub_headers_for_monitor(dict(response.headers)) if response is not None else {}
        )
        content_length = (
            len(response.body) if response is not None and isinstance(response.body, bytes) else 0
        )

        batch.add(
            PendingEntry(
                type="request",
                summary=f"{request.method} {request.path}",
                status=str(status_code),
                duration_ms=duration_ms,
                family_hash=fhash,
                user_id=uid,
                tags=tags,
                is_error=status_code >= 500 or raised is not None,
                content={
                    "method": request.method,
                    "path": request.path,
                    "full_url": request.full_url,
                    "route": route_name,
                    "status": status_code,
                    "duration_ms": duration_ms,
                    "ip": request.ip,
                    "user_agent": request.headers.get("user-agent", ""),
                    "headers": headers,
                    "query": query_params,
                    "response_headers": response_headers,
                    "response_bytes": content_length,
                    "query_count": batch.query_count,
                    "query_duration_ms": round(batch.query_duration_ms, 3),
                },
            )
        )

        async def _flush_after_response() -> None:
            try:
                with recording_paused():
                    runtime = await read_runtime_settings()
                if _matches_ignored(request.path, runtime.ignored_paths):
                    batch.ignored = True
                    return
                await flush_batch(batch)
            finally:
                end_batch(token)

        request.after_response(_flush_after_response)
