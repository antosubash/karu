"""Subscribe a socket, reply ``subscription_succeeded``, and replay history for ``since_seq``.

Live frames for the channel are held until the reply is queued. With a history backend the
channel's ``last_seq`` (and, for a resume, the stored frames after ``since_seq``) is read
meanwhile, so the client sees: ``subscription_succeeded`` (with ``seq``), replayed frames in
order, then live frames with ``seq > last_seq`` — no gaps and no duplicates. When history
cannot cover ``since_seq`` the client gets ``karu_internal:resume_failed`` and must re-sync
its state.
"""

from __future__ import annotations

from typing import Any

from karu.reverb.access import Access
from karu.reverb.backends import HistoryWindow
from karu.reverb.connection import ChannelMember, Connection
from karu.reverb.hub import ChannelHub

__all__ = ["RESUME_FAILED", "SUBSCRIPTION_SUCCEEDED", "parse_since_seq", "subscribe_and_reply"]

SUBSCRIPTION_SUCCEEDED = "karu_internal:subscription_succeeded"
RESUME_FAILED = "karu_internal:resume_failed"
_MAX_SEQ = 2**63 - 1
REPLAY_STALL_SECONDS = 10.0


def parse_since_seq(raw: object) -> tuple[bool, int | None]:
    """Validate a client ``since_seq`` (absent/None, or an int in ``0..2**63-1``)."""
    if raw is None:
        return True, None
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= _MAX_SEQ:
        return False, None
    return True, raw


def _presence_payload(members: list[ChannelMember]) -> dict[str, Any]:
    return {
        "presence": {
            "ids": [m.id for m in members],
            "hash": {m.id: dict(m.info) for m in members},
            "count": len(members),
        }
    }


async def subscribe_and_reply(
    hub: ChannelHub,
    conn: Connection,
    channel: str,
    *,
    member: ChannelMember | None,
    since_seq: int | None = None,
    access: Access | None = None,
) -> None:
    """Subscribe ``conn`` to ``channel`` and send the protocol replies (see module doc).

    Pass the ``access`` that was checked for it: ``AccessEndedError`` is raised if it has ended.
    """
    history = hub.history
    window: HistoryWindow | None = None
    conn.hold(channel)
    try:
        if channel.startswith("presence-") and member is not None:
            payload = _presence_payload(await hub.join(channel, conn, member, access=access))
        else:
            hub.subscribe(channel, conn, member=member, access=access)
            payload = {}
        if history is not None:
            window = await history.since(channel, since_seq)
            payload["seq"] = window.last_seq
    except BaseException:
        conn.release(channel)
        raise
    if channel not in conn.channels:  # removed from it, or disconnected, in the meantime
        conn.release(channel)
        return
    hub.send(conn, SUBSCRIPTION_SUCCEEDED, payload, channel=channel)
    if since_seq is not None and (window is None or not window.complete):
        failed: dict[str, Any] = {"since_seq": since_seq}
        failed["seq"] = window.last_seq if window is not None else None
        failed["reason"] = "history_disabled" if window is None else "history_gap"
        hub.send(conn, RESUME_FAILED, failed, channel=channel)
    elif window is not None:
        for seq, event, data in window.frames:
            # A long replay waits for the client; only one that stops reading is too slow.
            if not await conn.wait_for_room(stall=REPLAY_STALL_SECONDS):
                hub.drop_slow(conn)
                return
            if channel not in conn.channels:
                break
            frame = {"channel": channel, "event": event, "data": data, "seq": seq}
            conn.offer(frame, channel=channel, replay=True)
    conn.release(channel, after_seq=window.last_seq if window is not None else None)
