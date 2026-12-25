"""In-process WebSocket channel hub with bounded per-socket outboxes (Karu Reverb).

``ChannelHub`` is the local delivery engine; cross-node fan-out lives in ``karu.broadcast``
(``BROADCAST_DRIVER=redis``). Every App owns one hub at ``app.reverb``.
"""

from __future__ import annotations

from karu.reverb._authorize import ChannelAuthFn, ChannelAuthResult, is_valid_channel_name
from karu.reverb.access import Access, AccessEndedError
from karu.reverb.backends import (
    MEMBER_ADDED,
    MEMBER_REMOVED,
    HistoryBackend,
    HistoryWindow,
    PresenceBackend,
    is_internal_event,
    window_from,
)
from karu.reverb.commands import ReverbStartCommand
from karu.reverb.connection import (
    ACCESS_ENDED_CLOSE,
    DEFAULT_OUTBOX_SIZE,
    RECONNECT_CLOSE,
    SLOW_CONSUMER_CLOSE,
    ChannelMember,
    Connection,
    generate_socket_id,
    is_valid_socket_id,
)
from karu.reverb.handshake import HandshakeRejectedError, authenticate_websocket
from karu.reverb.hub import ChannelHub
from karu.reverb.protocol import CONNECTION_ESTABLISHED, MessageHandler, member_from_auth, serve
from karu.reverb.resume import RESUME_FAILED, SUBSCRIPTION_SUCCEEDED, subscribe_and_reply
from karu.reverb.signing import ChannelAuthSigner

__all__ = [
    "ACCESS_ENDED_CLOSE",
    "CONNECTION_ESTABLISHED",
    "DEFAULT_OUTBOX_SIZE",
    "MEMBER_ADDED",
    "MEMBER_REMOVED",
    "RECONNECT_CLOSE",
    "RESUME_FAILED",
    "SLOW_CONSUMER_CLOSE",
    "SUBSCRIPTION_SUCCEEDED",
    "Access",
    "AccessEndedError",
    "ChannelAuthFn",
    "ChannelAuthResult",
    "ChannelAuthSigner",
    "ChannelHub",
    "ChannelMember",
    "Connection",
    "HandshakeRejectedError",
    "HistoryBackend",
    "HistoryWindow",
    "MessageHandler",
    "PresenceBackend",
    "ReverbStartCommand",
    "authenticate_websocket",
    "generate_socket_id",
    "is_internal_event",
    "is_valid_channel_name",
    "is_valid_socket_id",
    "member_from_auth",
    "serve",
    "subscribe_and_reply",
    "window_from",
]
