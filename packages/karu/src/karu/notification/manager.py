"""Per-App NotificationManager, SendNotificationJob, and custom channel registration."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from karu._internal.scope import require_app
from karu.i18n import preferred_locale, use_locale
from karu.notification.channels import (
    BroadcastNotificationChannel,
    DatabaseNotificationChannel,
    MailNotificationChannel,
)
from karu.notification.inbox import NotificationInbox
from karu.notification.push.channel import PushNotificationChannel
from karu.notification.types import (
    Notification,
    NotificationChannel,
    NotificationError,
    SentNotification,
    ShouldQueue,
)

type NotificationInterceptorFn = Callable[[SentNotification], Any]

__all__ = [
    "NotificationInterceptorFn",
    "NotificationManager",
    "SendNotificationJob",
]


def _normalize_notifiables(notifiables: Any) -> list[Any]:
    if notifiables is None:
        return []
    if isinstance(notifiables, (str, bytes, bytearray, Mapping)):
        return [notifiables]
    if isinstance(notifiables, Iterable):
        return list(notifiables)
    return [notifiables]


@dataclass(slots=True)
class SendNotificationJob:
    """Allowlisted JSON-only queue job delivering a queued notification channel."""

    __karu_job_name__ = "karu.notification.send"
    after_commit = True

    channel: str
    notification_type: str
    payload: dict[str, Any]
    tries: int = field(default=3, kw_only=True, repr=False, compare=False)
    backoff: float | tuple[float, ...] = field(
        default=(1.0, 5.0, 30.0), kw_only=True, repr=False, compare=False
    )
    timeout: float | None = field(default=None, kw_only=True, repr=False, compare=False)
    notifiable: Any = field(default=None, kw_only=True, repr=False, compare=False)
    notification: Any = field(default=None, kw_only=True, repr=False, compare=False)

    def to_payload(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "notification_type": self.notification_type,
            "payload": dict(self.payload),
        }

    async def handle(self) -> None:
        app = require_app("karu.notification.send")
        await app.notifications.deliver_queued(self.channel, self.notification_type, self.payload)


class NotificationManager:
    """Per-application multi-channel notification dispatcher (zero global state)."""

    def __init__(
        self,
        app: Any,
        *,
        channels: Mapping[str, NotificationChannel] | None = None,
        queue_resolver: Callable[[], Any] | None = None,
    ) -> None:
        self._app = app
        self._queue_resolver = queue_resolver
        self._channels: dict[str, NotificationChannel] = {
            "mail": MailNotificationChannel(app),
            "database": DatabaseNotificationChannel(app),
            "broadcast": BroadcastNotificationChannel(app),
            "push": PushNotificationChannel(app),
        }
        if channels:
            for name, ch in channels.items():
                self.register_channel(name, ch)
        self.interceptor: NotificationInterceptorFn | None = None

    def set_interceptor(self, fn: NotificationInterceptorFn | None) -> None:
        """Install or clear an instance-scoped interceptor (used by NotificationFake)."""
        self.interceptor = fn

    def register_channel(self, name: str, channel: NotificationChannel) -> None:
        cleaned = name.strip()
        if not cleaned:
            raise NotificationError("Notification channel name must be non-empty.")
        if not isinstance(channel, NotificationChannel):
            raise TypeError(
                f"Notification channel {cleaned!r} must implement NotificationChannel.send()."
            )
        self._channels[cleaned] = channel

    def channel(self, name: str) -> NotificationChannel:
        found = self._channels.get(name)
        if found is None:
            raise NotificationError(f"Notification channel {name!r} is not registered.")
        return found

    def channel_names(self) -> tuple[str, ...]:
        return tuple(self._channels)

    def _resolve_channels(
        self, notifiable: Any, notification: Notification, override: Sequence[str] | str | None
    ) -> tuple[str, ...]:
        raw = notification.via(notifiable) if override is None else override
        if isinstance(raw, str):
            raw = (raw,)
        return tuple(dict.fromkeys(str(c).strip() for c in raw if str(c).strip()))

    def inbox(self, notifiable: Any) -> NotificationInbox:
        """The stored notifications of ``notifiable``, as the ``database`` channel wrote them."""
        channel = self.channel("database")
        if not isinstance(channel, DatabaseNotificationChannel):
            raise NotificationError(
                "inbox() reads the built-in database channel; another one is registered."
            )
        return channel.inbox(notifiable)

    async def send_now(
        self,
        notifiables: Any,
        notification: Notification,
        *,
        channels: Sequence[str] | str | None = None,
    ) -> None:
        """Send ``notification`` immediately to every notifiable (ignoring ``ShouldQueue``)."""
        for notifiable in _normalize_notifiables(notifiables):
            with use_locale(preferred_locale(notifiable)):
                await self._send_now_to(notifiable, notification, channels)

    async def _send_now_to(
        self, notifiable: Any, notification: Notification, channels: Sequence[str] | str | None
    ) -> None:
        """Deliver to one recipient, whose language is already active."""
        target_channels = self._resolve_channels(notifiable, notification, channels)
        if not target_channels:
            return
        if self.interceptor is not None:
            self.interceptor(
                SentNotification(
                    notifiable=notifiable,
                    notification=notification,
                    channels=target_channels,
                    queued=False,
                )
            )
            return
        for ch_name in target_channels:
            ch = self.channel(ch_name)
            await ch.send(notifiable, notification)

    async def send(
        self,
        notifiables: Any,
        notification: Notification,
    ) -> None:
        """Send ``notification``, queueing via ``karu.queue`` if it implements ``ShouldQueue``."""
        should_queue = isinstance(notification, ShouldQueue)
        queue_mgr = self._queue_resolver() if self._queue_resolver is not None else None
        if not should_queue or queue_mgr is None:
            await self.send_now(notifiables, notification)
            return

        if not queue_mgr.registry.is_registered(SendNotificationJob.__karu_job_name__):
            queue_mgr.register_job(SendNotificationJob)

        for notifiable in _normalize_notifiables(notifiables):
            with use_locale(preferred_locale(notifiable)):
                await self._queue_to(queue_mgr, notifiable, notification)

    async def _queue_to(self, queue_mgr: Any, notifiable: Any, notification: Any) -> None:
        """Render and queue one recipient's channels, whose language is already active."""
        target_channels = self._resolve_channels(notifiable, notification, None)
        if not target_channels:
            return
        if self.interceptor is not None:
            self.interceptor(
                SentNotification(
                    notifiable=notifiable,
                    notification=notification,
                    channels=target_channels,
                    queued=True,
                )
            )
            return
        # Prepare every channel first, so that one that fails leaves nothing half queued.
        jobs = [self._queued_job(name, notifiable, notification) for name in target_channels]
        for job_obj in jobs:
            await queue_mgr.dispatch(
                job_obj,
                queue=notification.queue,
                connection=notification.connection,
                after_commit=notification.after_commit,
            )

    def _queued_job(self, ch_name: str, notifiable: Any, notification: Any) -> SendNotificationJob:
        """Render ``notification`` for one channel into a job with its ``ShouldQueue`` options."""
        prepare_fn = getattr(self.channel(ch_name), "prepare_queued", None)
        if not callable(prepare_fn):
            raise NotificationError(
                f"Channel {ch_name!r} does not support queued delivery "
                "(implement prepare_queued() and send_queued())."
            )
        return SendNotificationJob(
            channel=ch_name,
            notification_type=notification.database_type(),
            payload=prepare_fn(notifiable, notification),
            tries=notification.tries,
            backoff=notification.backoff,
            timeout=notification.timeout,
            notifiable=notifiable,
            notification=notification,
        )

    async def deliver_queued(
        self, channel_name: str, notification_type: str, payload: Mapping[str, Any]
    ) -> Any:
        """Deliver a previously serialized queued notification payload on ``channel_name``."""
        ch = self.channel(channel_name)
        deliver_fn = getattr(ch, "send_queued", None)
        if not callable(deliver_fn):
            raise NotificationError(
                f"Channel {channel_name!r} does not implement send_queued() for queued delivery "
                f"of {notification_type!r}."
            )
        return await deliver_fn(payload)
