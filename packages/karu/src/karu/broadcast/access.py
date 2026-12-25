"""End the access of open sockets: after a logout, a new password, or a removal from a channel."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.callables import await_if_needed
from karu._internal.scope import after_commit, current_app, current_unit, require_app
from karu.broadcast.channels import Channel, channel_name
from karu.finish import on_finish_for
from karu.reverb.access import user_key
from karu.reverb.handshake import WS_UNIT_KEY

__all__ = ["disconnect_after_login_ends", "disconnect_user", "remove_from_channel"]


async def disconnect_user(user: Any) -> None:
    """Close every socket of ``user``, on every server, once the active transaction commits.

    Clients connect again and are checked again, so call it after the change that should lock the
    user out, such as blocking or deleting the account. ``SessionGuard`` calls it for logouts and
    new passwords. Raises if the other servers can't be told, because Redis is down: call it again,
    or call it from a queue job.
    """
    app = require_app("karu.broadcast.disconnect_user")
    await await_if_needed(after_commit(_ending(app, user_key(user), None)))


async def remove_from_channel(channel: str | Channel, user: Any) -> None:
    """Unsubscribe ``user``'s sockets from ``channel``, once the active transaction commits.

    Call it after the change that makes the channel's authorizer refuse them.
    """
    app = require_app("karu.broadcast.remove_from_channel")
    await await_if_needed(after_commit(_ending(app, user_key(user), channel_name(channel))))


async def disconnect_after_login_ends(user: str) -> None:
    """For login code: close the sockets of the user with this ``user_key``.

    In an HTTP request that happens at the end, after the session is stored: a client that
    connects again before that would be let in with the old one. Elsewhere it waits only for the
    active transaction. The login has ended either way, so a failure is reported, not raised.
    Does nothing without an app, for login code used on its own.
    """
    app, unit = current_app(), current_unit()
    if app is None or unit is None or getattr(app, "broadcaster", None) is None:
        return
    end = _ending(app, user, None)
    if unit.request is not None and unit.finisher is not None and not unit.get_extra(WS_UNIT_KEY):
        after_commit(lambda: on_finish_for(("karu.disconnect", user), end))
        return

    async def end_or_report() -> None:
        try:
            await end()
        except Exception as exc:
            await app.error_reporter.report(exc, phase="broadcast")

    await await_if_needed(after_commit(end_or_report))


def _ending(app: Any, user: str, channel: str | None) -> Callable[[], Awaitable[None]]:
    async def end() -> None:
        await app.broadcaster.end_access(user, channel)

    return end
