"""Ends push notifications on a device when its login ends.

A cookie remembers which device of which user the browser is. Karu's script in the page only looks
at whether it is there and has changed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from karu._internal.auth_cookies import queue_auth_cookie
from karu._internal.callables import await_if_needed
from karu._internal.scope import after_commit, current_app, current_unit
from karu._internal.signing import sign_message, verify_message
from karu.cookie import FOREVER_MAX_AGE, Cookie
from karu.cookie import forget as forget_cookie
from karu.finish import on_finish_for
from karu.strings.ids import ulid
from karu.web.request import Request

__all__ = [
    "COOKIE_NAME",
    "PushDevice",
    "device_cookie",
    "follow_login",
    "forget_device",
    "forget_devices",
    "forgotten_cookie",
    "read_device",
]

COOKIE_NAME = "karu_push"
_PUSH_SIGN_DOMAIN = "push-device"


@dataclass(frozen=True, slots=True)
class PushDevice:
    """The stored device that this browser is, and the ``user_key`` of its user."""

    id: str
    user_key: str


def read_device(request: Request) -> PushDevice | None:
    encrypter = request.app.encrypter
    if encrypter is None:
        return None
    parts = request.cookies.get(COOKIE_NAME, "").split(".")
    match parts:
        case [device_id, user_key, nonce, sig] if device_id and user_key and nonce and sig:
            payload = f"{device_id}.{user_key}.{nonce}".encode()
            keys = encrypter.sign_keys(domain=_PUSH_SIGN_DOMAIN)
            if verify_message(keys, payload, sig):
                return PushDevice(device_id, user_key)
    return None


def device_cookie(app: Any, device: PushDevice) -> Cookie:
    """Remember the device. The last part is new each time, for the script to see the change."""
    encrypter = app.encrypter
    if encrypter is None:
        raise RuntimeError("Push device cookies require APP_KEY to be configured.")
    session = app.config.session
    payload = f"{device.id}.{device.user_key}.{ulid()}"
    sig = sign_message(encrypter.sign_keys(domain=_PUSH_SIGN_DOMAIN), payload.encode())
    return Cookie(
        name=COOKIE_NAME,
        value=f"{payload}.{sig}",
        max_age=FOREVER_MAX_AGE,
        path=str(session.path),
        domain=session.domain,
        secure=bool(session.secure),
        httponly=False,
        samesite="lax",
    )


def forgotten_cookie(app: Any) -> Cookie:
    session = app.config.session
    return forget_cookie(
        COOKIE_NAME, path=str(session.path), domain=session.domain, secure=bool(session.secure)
    )


def _uses_push(app: Any) -> bool:
    runtime = getattr(app, "pwa", None)
    return runtime is not None and runtime.pwa.push is not None


async def _report_failure(app: Any, change: Callable[[], Awaitable[Any]]) -> None:
    """The login has ended or begun either way, so a failure is reported, not raised."""
    try:
        await change()
    except Exception as exc:
        await app.error_reporter.report(exc, phase="push")


def _forget_login(app: Any, login: str | None, *, keep: str | None = None) -> None:
    """Delete what the ended ``login`` has stored, at the end of the request.

    Only then is its session gone from the store. A device that is being stored at this moment is
    either there by then, or its request finds the session gone and deletes it.
    """
    unit = current_unit()
    if login is None or unit is None or unit.request is None or unit.finisher is None:
        return
    on_finish_for(
        ("karu.push", login),
        lambda: _report_failure(app, lambda: app.push.forget_login(login, keep=keep)),
    )


async def forget_device(request: Request, login: str | None) -> None:
    """For login code, at the end of ``login``: this browser gets no more notifications."""
    app, device = request.app, read_device(request)
    if not _uses_push(app):
        return
    _forget_login(app, login)
    if COOKIE_NAME not in request.cookies:
        return
    queue_auth_cookie(forgotten_cookie(app))
    if device is not None:
        await _report_failure(app, lambda: app.push.forget_key(device.user_key, device.id))


async def follow_login(request: Request, user_key: str, former: str | None) -> None:
    """For login code, at a login: the browser no longer gets what is for another user.

    For the same user the script in the page stores the device again, because a new password has
    deleted it. ``former`` is the login that this one takes the place of.
    """
    device = read_device(request)
    if device is None or device.user_key != user_key:
        await forget_device(request, former)
    elif _uses_push(request.app):
        _forget_login(request.app, former, keep=device.id)
        queue_auth_cookie(device_cookie(request.app, device))


async def forget_devices(user_key: str) -> None:
    """For login code, after a new password: the user's devices have to log in again.

    Waits for the active transaction. Before its commit, another request still sees the old
    password, and could store a device that this doesn't see.
    """
    app: Any = current_app()
    if _uses_push(app):
        forget = partial(_report_failure, app, lambda: app.push.forget_key(user_key))
        await await_if_needed(after_commit(forget))
