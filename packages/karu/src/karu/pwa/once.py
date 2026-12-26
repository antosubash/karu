"""``OncePerSubmission()``: a form that a browser sends twice is handled once."""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import TYPE_CHECKING, Final

from karu._internal.errors import BadRequestError, ConflictError
from karu._internal.json import encode_json
from karu.middleware.base import Next
from karu.pwa.owner import KEEP_FORMS_FOR, signed_in_key
from karu.web.request import Request
from karu.web.response import Response, no_content

if TYPE_CHECKING:
    from karu.cache.lock import AtomicLock
    from karu.cache.repository import Repository

__all__ = ["SUBMISSION_HEADER", "OncePerSubmission"]

SUBMISSION_HEADER: Final = "X-Karu-Submission"
_ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class OncePerSubmission:
    """Handle each form of ``karuPwa.queue()`` and ``data-pwa-queue`` once.

    When the connection breaks before the answer arrives, the browser can't know whether the form
    was handled, and sends it again under the same id. The repeat gets an empty 204 answer. A
    form whose handler failed, or answered with an error, can be sent again.

    Put it after ``StartSession()`` and ``ValidateCSRFToken()``. Requests without an id pass
    untouched. The ids are in the app's cache, or the cache ``store`` that you name. All
    processes must share that store. ``running_for`` is the longest a handler may take, in seconds:
    after a crash, the form can be sent again that much later.
    """

    def __init__(
        self,
        *,
        store: str | None = None,
        keep_for: float = KEEP_FORMS_FOR + 86400,
        running_for: float = 600.0,
    ) -> None:
        if keep_for <= 0 or running_for <= 0:
            raise ValueError("OncePerSubmission needs a keep_for and running_for above 0.")
        self._store = store
        self._keep_for = keep_for
        self._running_for = running_for

    async def handle(self, request: Request, next: Next) -> Response:
        submission = request.headers.get(SUBMISSION_HEADER)
        if submission is None or request.method in _SAFE_METHODS:
            return await next(request)
        if _ID_RE.fullmatch(submission) is None:
            raise BadRequestError(f"{SUBMISSION_HEADER} is not a valid id.")
        cache = request.app.cache.use(self._store)
        key = _key(request, submission)
        running = cache.lock(f"{key}:running", seconds=self._running_for)
        done = False
        try:
            # In here, because a cancelled request may have got the lock without hearing of it.
            # Giving it back does nothing when it is another request's.
            if not await running.acquire():
                raise _still_running()
            # Asked for inside the lock, so a repeat can't come between the handler and its mark.
            if await cache.has(key):
                return no_content()
            response = await next(request)
            # A guard that turned the visitor away says why, also when it answers a redirect.
            done = response.status < 400 and request.reason is None
            return response
        finally:
            # Also when the request ends right here, because the work is done or undone by now.
            await asyncio.shield(self._settle(request, cache, key, running, done=done))

    async def _settle(
        self, request: Request, cache: Repository, key: str, running: AtomicLock, *, done: bool
    ) -> None:
        if done:
            try:
                await cache.put(key, True, self._keep_for)
            except Exception as exc:
                # The visitor still gets the answer. The lock stays, against a repeat right now.
                await request.report(exc, phase="once_per_submission")
                return
        await running.release()


def _key(request: Request, submission: str) -> str:
    """Name the form of this user. Nobody else's request can find it, even with the same id."""
    from karu.reverb.access import current_user_key

    user = current_user_key() or signed_in_key(request) or ""
    name = encode_json([user, request.method, request.path, submission])
    return f"karu:once:{hashlib.sha256(name).hexdigest()}"


def _still_running() -> ConflictError:
    # The worker keeps a form that gets a Retry-After. Without one, a 409 is the app's own refusal.
    return ConflictError("This form is still being handled.", headers={"Retry-After": "5"})
