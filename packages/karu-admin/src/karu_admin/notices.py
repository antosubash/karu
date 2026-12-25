"""Tells admins by mail what needs attention."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from urllib.parse import urljoin

from karu import App, require_app
from karu.cache import AtomicLock
from karu.dates import now
from karu.i18n import gettext as _
from karu.mail import Address, Email

from karu_admin.attention import Problem

__all__ = ["mail_new"]

_AGAIN_AFTER = 23 * 3_600.0
"""A bit less than a day, so that a daily check doesn't come a moment too early."""

_GONE_AFTER = 3_600.0
"""How long a problem must be away to count as solved. A slow check or a retry hides it shortly."""

_CACHE_TIMEOUT = 3.0
_LOCK_SECONDS = 120.0

_MORE_AFTER = 3_600.0
"""How long to wait before mailing that more of the same failed."""

type _Told = dict[str, tuple[float, float | None, int]]
"""When each problem was last mailed, since when it is away, if it is, and the fewest failures since
that mail."""


async def mail_new(problems: Sequence[Problem], receivers: Sequence[Address]) -> int:
    """Mail the problems that these receivers don't know yet. Return how many those are.

    They know one for a day, unless it was solved in between. The cache remembers this. If it
    doesn't answer, every problem is mailed.
    """
    app = require_app("karu_admin")
    addresses = ",".join(sorted({receiver.email for receiver in receivers}))
    key = "karu_admin:told:" + hashlib.sha256(addresses.encode()).hexdigest()
    lock = app.cache.lock(f"{key}:lock", seconds=_LOCK_SECONDS)
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            if not await lock.acquire():
                return 0  # another check is mailing them right now
            told: _Told = await app.cache.get(key) or {}
    except Exception as exc:
        await app.error_reporter.report(exc, phase="admin.check")
        told = {}
    try:
        return await _mail_new(app, key, told, problems, receivers)
    finally:
        await _release(app, lock)


async def _mail_new(
    app: App, key: str, told: _Told, problems: Sequence[Problem], receivers: Sequence[Address]
) -> int:
    moment = now().timestamp()
    silent = {
        problem.kind.removesuffix(".no_answer")
        for problem in problems
        if problem.kind.endswith(".no_answer")
    }
    counts = {problem.kind: problem.count for problem in problems}
    known: _Told = {
        name: (mailed, away, count if _part(name) in silent else min(count, counts.get(name, 0)))
        for name, (mailed, away, count) in told.items()
        if mailed > moment - _AGAIN_AFTER and (away is None or away > moment - _GONE_AFTER)
    }
    new = [problem for problem in problems if _is_new(problem, known, moment)]
    if new:
        subject = _("{app} needs attention", app=app.config.app.name)
        await app.mail.send(Email().to(*receivers).subject(subject).text(_text(app, new)))
    here = {name for problem in problems for name in _names(problem)}
    known = {
        name: (mailed, None if name in here else away or moment, count)
        for name, (mailed, away, count) in known.items()
    } | {name: (moment, None, counts.get(name, 0)) for problem in new for name in _names(problem)}
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            await app.cache.put(key, known, ttl=86_400)
    except Exception as exc:
        await app.error_reporter.report(exc, phase="admin.check")
    return len(new)


async def _release(app: App, lock: AtomicLock) -> None:
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            await lock.release()
    except Exception as exc:
        await app.error_reporter.report(exc, phase="admin.check")


def _is_new(problem: Problem, known: _Told, moment: float) -> bool:
    if not _names(problem) <= known.keys():
        return True
    mailed, _away, count = known[problem.kind]
    return problem.count > count and mailed <= moment - _MORE_AFTER


def _part(name: str) -> str:
    return name.partition(".")[0]


def _names(problem: Problem) -> set[str]:
    return {problem.kind, *(f"{problem.kind}:{thing}" for thing in problem.about)}


def _text(app: App, problems: Sequence[Problem]) -> str:
    panel = app.urls.route("admin.dashboard")
    lines = [
        f"- {problem.text}" + (f"\n  {urljoin(panel, problem.url)}" if problem.url else "")
        for problem in problems
    ]
    lines += ["", _("The admin panel: {url}", url=panel)]
    return "\n".join(lines)
