"""TestClient mixin: per-App fakes (events, queue, disks, HTTP, processes, mail, broadcasts,
features, SMS, Slack, notifications) and the in-process WebSocket driver."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from karu.testing.broadcast import BroadcastFake
from karu.testing.event import EventFake
from karu.testing.feature import FeatureFake
from karu.testing.httpclient import HttpFake
from karu.testing.mail import MailFake
from karu.testing.notification import NotificationFake
from karu.testing.process import ProcessFake
from karu.testing.queue import QueueFake
from karu.testing.search import SearchFake
from karu.testing.slack import SlackFake
from karu.testing.sms import SmsFake
from karu.testing.storage import StorageFake
from karu.testing.websocket import WebSocketSession
from karu.testing.workflow import WorkflowFake

__all__ = ["ClientFakesMixin"]


class ClientFakesMixin:
    """Fake factories shared by TestClient; each binds to the client's own App."""

    _app: Any
    _base_url: str

    def fake_events(self, *, except_: Sequence[type[Any]] = ()) -> EventFake:
        return EventFake(self._app.events, except_=except_)

    def fake_queue(self) -> QueueFake:
        return QueueFake(self._app.queue)

    def fake_disk(self, name: str = "local") -> StorageFake:
        return self._app.storage.fake(name)

    def fake_http(self) -> HttpFake:
        return HttpFake()

    def fake_process(self) -> ProcessFake:
        return ProcessFake()

    def fake_mail(self) -> MailFake:
        return MailFake(self._app.mail)

    def fake_broadcast(self) -> BroadcastFake:
        """Record this App's broadcasts instead of publishing them (``with``/``async with``)."""
        return BroadcastFake(self._app.broadcaster)

    def features(self) -> FeatureFake:
        """Swap this App's FeatureManager for a recording fake (``with``/``async with``)."""
        return FeatureFake(self._app)

    def fake_features(self) -> FeatureFake:
        """Alias for ``client.features()``."""
        return self.features()

    def fake_sms(self) -> SmsFake:
        """Swap this App's SmsManager for a recording fake (``with``/``async with``)."""
        return SmsFake(self._app)

    def fake_slack(self) -> SlackFake:
        """Swap this App's SlackManager for a recording fake (``with``/``async with``)."""
        return SlackFake(self._app)

    def fake_notifications(self) -> NotificationFake:
        """Record this App's notifications instead of delivering them (``with``/``async with``)."""
        return NotificationFake(self._app)

    def fake_search(self) -> SearchFake:
        """Swap this App's SearchManager for a recording fake (``with``/``async with``)."""
        return SearchFake(self._app)

    def fake_workflows(self) -> WorkflowFake:
        """Swap this App's WorkflowManager for a recording fake (``with``/``async with``)."""
        return WorkflowFake(self._app)

    def websocket(
        self,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> WebSocketSession:
        """Open ``path`` as a WebSocket against the App (sends the client's cookie jar).

        ``async with client.websocket("/ws") as ws: await ws.send_json(...)``;
        ``await ws.receive_json()`` raises ``WebSocketClosed`` when the server closes.
        """
        jar: dict[str, str] = dict(getattr(self, "cookies", {}))
        if cookies:
            jar.update(cookies)
        return WebSocketSession(
            self._app, path, headers=headers, cookies=jar, base_url=self._base_url, timeout=timeout
        )
