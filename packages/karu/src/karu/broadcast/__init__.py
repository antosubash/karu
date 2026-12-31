"""Broadcast application events to WebSocket channels (per-App driver over ``karu.reverb``).

Events opt in by defining ``broadcast_on()``; dispatching them with ``karu.event.dispatch``
(or calling :func:`broadcast`) publishes through ``app.broadcaster`` using the driver chosen by
``BROADCAST_DRIVER`` (``local``, ``redis``, ``log``, ``null``).
"""

from __future__ import annotations

from karu.broadcast.access import disconnect_user, remove_from_channel
from karu.broadcast.auth import AUTH_PATH, authorize_channel, routes
from karu.broadcast.broadcaster import Broadcaster, BroadcastRecorder
from karu.broadcast.channels import Channel, PresenceChannel, PrivateChannel, channel_name
from karu.broadcast.context import (
    SOCKET_ID_HEADER,
    broadcast,
    excluded_socket,
    send,
    socket_id,
    to_others,
)
from karu.broadcast.contracts import (
    BroadcastDispatched,
    BroadcastDriver,
    BroadcastMessage,
    BroadcastsOn,
)
from karu.broadcast.drivers import LocalDriver, LogDriver, NullDriver
from karu.broadcast.job import BroadcastJob
from karu.broadcast.redis_driver import RedisDriver

__all__ = [
    "AUTH_PATH",
    "SOCKET_ID_HEADER",
    "BroadcastDispatched",
    "BroadcastDriver",
    "BroadcastJob",
    "BroadcastMessage",
    "BroadcastRecorder",
    "Broadcaster",
    "BroadcastsOn",
    "Channel",
    "LocalDriver",
    "LogDriver",
    "NullDriver",
    "PresenceChannel",
    "PrivateChannel",
    "RedisDriver",
    "authorize_channel",
    "broadcast",
    "channel_name",
    "disconnect_user",
    "excluded_socket",
    "remove_from_channel",
    "routes",
    "send",
    "socket_id",
    "to_others",
]
