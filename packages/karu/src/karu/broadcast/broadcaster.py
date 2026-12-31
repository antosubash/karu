"""Per-App Broadcaster: prepares BroadcastsOn events and publishes now or via the queue."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Sequence
from typing import Any, Protocol

from karu._internal.json import decode_json, encode_client_json
from karu._internal.outage import service_errors
from karu._internal.payload import to_payload
from karu._internal.scope import current_tx
from karu.broadcast.channels import Channel, channel_name
from karu.broadcast.contracts import (
    BroadcastDispatched,
    BroadcastDriver,
    BroadcastMessage,
)
from karu.broadcast.job import BroadcastJob
from karu.reverb import ChannelHub, ChannelMember, is_valid_socket_id

__all__ = ["BroadcastRecorder", "Broadcaster"]

_logger = logging.getLogger("karu.broadcast")


class BroadcastRecorder(Protocol):
    """What a test fake implements to capture broadcasts instead of publishing them."""

    def record(self, message: BroadcastMessage, *, queued: bool) -> None: ...

    def record_ended_access(self, user: str, channel: str | None) -> None: ...


def _payload_of(event: Any) -> Any:
    shape = getattr(event, "broadcast_with", None)
    raw = shape() if callable(shape) else to_payload(event, computed=True)
    # Round-trip through the fail-closed encoder: SecretStr / Encrypted values are refused.
    return decode_json(encode_client_json(dict(raw) if not isinstance(raw, dict) else raw))


class Broadcaster:
    """Publishes broadcasts through one driver; ``app.broadcaster`` holds the App's instance."""

    def __init__(
        self,
        app: Any,
        driver: BroadcastDriver,
        *,
        hub: ChannelHub,
        queue: str | None = None,
        queue_connection: str | None = None,
    ) -> None:
        self._app = app
        self.driver = driver
        self.hub = hub
        self._queue = queue or None
        self._queue_connection = queue_connection or None
        self._fake: BroadcastRecorder | None = None
        self._warned_unheard = False

    # -- lifecycle -------------------------------------------------------------------------
    async def start(self) -> None:
        """Start the driver's listener when it has one (redis); no-op otherwise."""
        await self._call_driver("start")

    async def stop(self) -> None:
        await self._call_driver("stop")

    async def _call_driver(self, method: str) -> None:
        fn = getattr(self.driver, method, None)
        outcome = fn() if callable(fn) else None
        if inspect.isawaitable(outcome):
            await outcome

    async def members(self, channel: str | Channel) -> list[ChannelMember]:
        """Presence roster of ``channel`` across every node (redis driver) or this process."""
        return await self.hub.roster(channel_name(channel))

    def swap_recorder(self, recorder: BroadcastRecorder | None) -> BroadcastRecorder | None:
        """Install (or clear) a recorder such as ``BroadcastFake``; returns the previous one."""
        previous, self._fake = self._fake, recorder
        return previous

    # -- preparing -------------------------------------------------------------------------
    def prepare(self, event: Any, *, except_socket: str | None = None) -> BroadcastMessage | None:
        """Build the message for a BroadcastsOn event, or None when it should not broadcast."""
        when = getattr(event, "broadcast_when", None)
        if callable(when) and not when():
            return None
        raw_channels = event.broadcast_on()
        if isinstance(raw_channels, (str, Channel)):
            raw_channels = (raw_channels,)
        channels = tuple(dict.fromkeys(channel_name(c) for c in raw_channels))
        if not channels:
            return None
        name_fn = getattr(event, "broadcast_as", None)
        name = str(name_fn()) if callable(name_fn) else type(event).__name__
        return BroadcastMessage(
            channels=channels,
            event=name,
            data=_payload_of(event),
            except_socket=except_socket if is_valid_socket_id(except_socket) else None,
            source=event,
        )

    # -- publishing ------------------------------------------------------------------------
    async def event(self, event: Any, *, except_socket: str | None = None) -> None:
        """Broadcast a BroadcastsOn event: queued when ``broadcast_queued`` is true, else now.

        If Redis or the queue is down or refuses it, the error is reported and not raised: what the
        event announces has already happened. Once queued, a broadcast is tried again.
        Inside a transaction, a job that can't be queued raises.
        """
        message = self.prepare(event, except_socket=except_socket)
        if message is None:
            return
        queued = bool(getattr(event, "broadcast_queued", False))
        if self._fake is not None:
            self._fake.record(message, queued=queued)
            return
        if queued and current_tx() is not None:
            # The job belongs to the open transaction, which PostgreSQL drops if this fails.
            await self._enqueue(message, event)
        elif queued:
            await self._or_report(self._enqueue(message, event), message.event)
        else:
            await self._or_report(self.publish_message(message), message.event)

    async def publish(
        self,
        channels: Sequence[str | Channel] | str | Channel,
        event: str,
        data: Any = None,
        *,
        except_socket: str | None = None,
    ) -> None:
        """Publish an ad-hoc message (not an event object) immediately.

        Like :meth:`event`, it reports a failure to send instead of raising it.
        """
        if isinstance(channels, (str, Channel)):
            channels = (channels,)
        message = BroadcastMessage(
            channels=tuple(dict.fromkeys(channel_name(c) for c in channels)),
            event=event,
            data=decode_json(encode_client_json(data)),
            except_socket=except_socket if is_valid_socket_id(except_socket) else None,
        )
        await self._or_report(self.publish_message(message), message.event)

    async def _or_report(self, sending: Awaitable[None], event: str) -> None:
        try:
            await sending
        except service_errors() as exc:
            await self._app.error_reporter.report(exc, phase="broadcast", broadcast_event=event)

    def _warn_if_unheard(self) -> None:
        """Say so when a worker or command broadcasts with a driver that stays in its process."""
        if (
            self._warned_unheard
            or not getattr(self.driver, "in_process", False)
            or self._app.serving
            or self.hub.has_connections
        ):
            return
        self._warned_unheard = True
        _logger.warning(
            "A broadcast was sent from a process that serves no browsers, such as a queue worker, "
            "with BROADCAST_DRIVER=local: nobody receives it. Set BROADCAST_DRIVER=redis."
        )

    async def publish_message(self, message: BroadcastMessage) -> None:
        """Publish a prepared message through the driver (or the installed fake).

        Raises what the driver raises.
        """
        if self._fake is not None:
            self._fake.record(message, queued=False)
            return
        self._warn_if_unheard()
        await self.driver.publish(message)
        events = getattr(self._app, "events", None)
        if events is not None and events.has_listeners(BroadcastDispatched):
            try:
                await events.dispatch(
                    BroadcastDispatched(
                        channels=message.channels,
                        event_name=message.event,
                        driver=type(self.driver).__name__,
                    )
                )
            except Exception as exc:
                reporter = getattr(self._app, "error_reporter", None)
                if reporter is not None:
                    await reporter.report(exc, phase="broadcast.event")

    async def end_access(self, user: str, channel: str | None = None) -> None:
        """End the access of the user with this ``user_key`` on every node.

        Apps call ``karu.broadcast.disconnect_user()`` and ``remove_from_channel()``. It also
        works while a fake records broadcasts. Raises if the other nodes can't be told.
        """
        self.hub.end_access(user, channel)
        if self._fake is not None:
            self._fake.record_ended_access(user, channel)
            return
        self._warn_if_unheard()
        await self.driver.end_access(user, channel)

    async def _enqueue(self, message: BroadcastMessage, event: Any) -> None:
        from karu.queue._manager_helpers import is_shared_driver

        queue = getattr(event, "broadcast_queue", None) or self._queue
        connection = getattr(event, "broadcast_connection", None) or self._queue_connection
        manager = self._app.queue
        if getattr(self.driver, "in_process", False) and is_shared_driver(manager.use(connection)):
            # A worker process cannot reach this process's sockets: defer in-process instead.
            async def _later() -> None:
                await self.publish_message(message)

            self._app.background(_later)
            return
        await manager.dispatch(
            BroadcastJob.from_message(message),
            queue=queue,
            connection=connection,
            after_commit=False,
        )
