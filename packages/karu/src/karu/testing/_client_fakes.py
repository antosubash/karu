"""TestClient mixin: per-App fakes (events, queue, disks, HTTP, processes, mail, broadcasts,
features, notifications, push, search, workflows, AI) and the in-process WebSocket driver."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any

from karu.audit.types import AuditConfig
from karu.testing._disk import DiskFake
from karu.testing._fakes import track
from karu.testing._lottery import LotteryFake
from karu.testing.ai import AIEmbeddings, AIFake, AIResponses
from karu.testing.audit import AuditFake
from karu.testing.broadcast import BroadcastFake
from karu.testing.event import EventFake
from karu.testing.feature import FeatureFake
from karu.testing.httpclient import HttpFake
from karu.testing.mail import MailFake
from karu.testing.notification import NotificationFake
from karu.testing.process import ProcessFake
from karu.testing.push import PushFake
from karu.testing.queue import QueueFake
from karu.testing.search import SearchFake
from karu.testing.settings import SettingsFake
from karu.testing.websocket import WebSocketSession
from karu.testing.workflow import WorkflowFake

__all__ = ["ClientFakesMixin"]


class ClientFakesMixin:
    """Fake factories shared by TestClient; each binds to the client's own App."""

    _app: Any
    _base_url: str

    _pending_fakes: list[Any]

    if TYPE_CHECKING:

        async def _asgi_entry(
            self, scope: MutableMapping[str, Any], receive: Any, send: Any
        ) -> None: ...

    def _require_fakes_entered(self) -> None:
        """Fail if a fake of this client was made and never entered, before anything real runs."""
        pending, self._pending_fakes = self._pending_fakes, []
        for fake in pending:
            if not fake.entered:
                raise RuntimeError(fake.never_entered())

    def fake_events(self, *, except_: Sequence[type[Any]] = ()) -> EventFake:
        """Record this App's events instead of running listeners (``with``/``async with``)."""
        return track(self, EventFake(self._app.events, except_=except_), "fake_events")

    def fake_queue(self) -> QueueFake:
        """Record this App's jobs instead of running them (``with``/``async with``)."""
        return track(self, QueueFake(self._app.queue), "fake_queue")

    def fake_disk(self, name: str | None = None) -> DiskFake:
        """``with client.fake_disk() as disk:`` replaces the named, or default, disk."""
        return track(self, DiskFake(self._app.storage, name), "fake_disk")

    def fake_http(self) -> HttpFake:
        """Answer outbound HTTP requests from rules (``with``/``async with``)."""
        return track(self, HttpFake(), "fake_http")

    def fake_process(self) -> ProcessFake:
        """Answer subprocess calls from rules (``with``/``async with``)."""
        return track(self, ProcessFake(), "fake_process")

    def fake_mail(self) -> MailFake:
        """Record this App's mail instead of sending it (``with``/``async with``)."""
        return track(self, MailFake(self._app.mail), "fake_mail")

    def fake_broadcast(self) -> BroadcastFake:
        """Record this App's broadcasts instead of publishing them (``with``/``async with``)."""
        return track(self, BroadcastFake(self._app.broadcaster), "fake_broadcast")

    def features(self) -> FeatureFake:
        """Swap this App's FeatureManager for a recording fake (``with``/``async with``)."""
        return track(self, FeatureFake(self._app), "features")

    def fake_features(self) -> FeatureFake:
        """Alias for ``client.features()``."""
        return self.features()

    def settings(self) -> SettingsFake:
        """Swap this App's SettingsManager for a recording fake (``with``/``async with``)."""
        return track(self, SettingsFake(self._app), "settings")

    def fake_settings(self) -> SettingsFake:
        """Alias for ``client.settings()``."""
        return self.settings()

    def fake_audit(self, *, config: AuditConfig | None = None) -> AuditFake:
        """Swap this App's AuditManager for a recording fake (``with``/``async with``)."""
        return track(self, AuditFake(self._app, config=config), "fake_audit")

    def fake_notifications(self) -> NotificationFake:
        """Record this App's notifications instead of delivering them (``with``/``async with``)."""
        return track(self, NotificationFake(self._app), "fake_notifications")

    def fake_push(self) -> PushFake:
        """Record what this App pushes to devices instead of sending it (``with``)."""
        return track(self, PushFake(self._app), "fake_push")

    def fake_search(self) -> SearchFake:
        """Swap this App's SearchManager for a recording fake (``with``/``async with``)."""
        return track(self, SearchFake(self._app), "fake_search")

    def fake_workflows(self) -> WorkflowFake:
        """Swap this App's WorkflowManager for a recording fake (``with``/``async with``)."""
        return track(self, WorkflowFake(self._app), "fake_workflows")

    def fake_ai(
        self,
        responses: AIResponses = "Fake answer.",
        *,
        embeddings: AIEmbeddings | None = None,
        embedding_dimensions: int = 8,
    ) -> AIFake:
        """Answer this App's agents and embeddings without a real model (sync/async context)."""
        return track(
            self,
            AIFake(
                self._app,
                responses,
                embeddings=embeddings,
                embedding_dimensions=embedding_dimensions,
            ),
            "fake_ai",
        )

    def lottery(self, sequence: Sequence[bool]) -> LotteryFake:
        """Fix the outcome of lottery draws (``with``)."""
        return track(self, LotteryFake(sequence), "lottery")

    def websocket(
        self,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> WebSocketSession:
        """Open ``path`` as a WebSocket against the App (sends cookies and honors ``acting_as``).

        ``async with client.websocket("/ws") as ws: await ws.send_json(...)``;
        ``await ws.receive_json()`` raises ``WebSocketClosed`` when the server closes.
        """
        self._require_fakes_entered()
        jar: dict[str, str] = dict(getattr(self, "cookies", {}))
        if cookies:
            jar.update(cookies)
        return WebSocketSession(
            self._asgi_entry,
            path,
            headers=headers,
            cookies=jar,
            base_url=self._base_url,
            timeout=timeout,
        )
