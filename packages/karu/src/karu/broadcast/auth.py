"""``POST /broadcasting/auth``: authorize private/presence channels through web middleware."""

from __future__ import annotations

from typing import Any

from karu._internal.errors import BadRequestError, ForbiddenError
from karu._internal.json import encode_client_json
from karu.reverb import is_valid_channel_name, is_valid_socket_id, member_from_auth
from karu.reverb.access import current_access
from karu.reverb.handshake import current_user_id, resolve_session_user
from karu.reverb.signing import signer_for
from karu.web.response import json_response

__all__ = ["AUTH_PATH", "authorize_channel", "routes"]

AUTH_PATH = "/broadcasting/auth"


async def authorize_channel(request: Any) -> Any:
    """Check ``channel_name`` with the App hub's authorizers and sign it for ``socket_id``.

    Accepts form or JSON input. Responds ``{"auth": token}`` (plus ``channel_data`` for
    presence channels); the client sends both in its ``karu:subscribe`` frame. 400 on malformed
    input, 403 when no authorizer allows the subscription, 500 (reported with the channel name)
    when an authorizer raises.
    """

    app = request.app
    data = await request.all_input()
    socket = data.get("socket_id")
    channel = data.get("channel_name")
    if not is_valid_socket_id(socket) or not is_valid_channel_name(channel):
        raise BadRequestError("socket_id and channel_name are required and must be well-formed.")
    signer = signer_for(app)
    if signer is None:
        raise RuntimeError("Broadcast channel auth requires APP_KEY (an active Encrypter).")
    await resolve_session_user(request)
    try:
        outcome = await app.reverb.can_subscribe(channel, request)
    except Exception as exc:
        # An authorizer bug is a server error (500); the normal error reporter logs
        # it once, and this note puts the channel in that report.
        exc.add_note(f"raised by the authorizer for broadcast channel {channel!r}")
        raise
    if not outcome:
        raise ForbiddenError("This channel subscription is not authorized.")
    access = current_access()
    if access is None:
        raise RuntimeError("Broadcast channel auth requires an active UnitScope.")
    if not channel.startswith("presence-"):
        return json_response({"auth": signer.sign(socket, channel, access=access)})
    member = member_from_auth(outcome, current_user_id())
    if member is None:
        raise ForbiddenError("Presence channels need an authenticated member id.")
    channel_data = encode_client_json(
        {"user_id": member.id, "user_info": dict(member.info)}
    ).decode()
    return json_response(
        {
            "auth": signer.sign(socket, channel, channel_data, access=access),
            "channel_data": channel_data,
        }
    )


def routes(router: Any, *, path: str = AUTH_PATH, name: str = "broadcasting.auth") -> None:
    """Register ``POST /broadcasting/auth`` on router (call it inside your web middleware group).

    Registering it where your session/auth/CSRF middleware applies is what makes
    ``karu.auth.user()`` available to channel authorizers.
    """
    router.post(path, authorize_channel).name(name)
