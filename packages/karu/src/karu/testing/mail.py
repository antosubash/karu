"""Instance-scoped MailFake helper for asserting sent and queued mail in tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, overload

from karu.mail.manager import Mailer
from karu.mail.message import Message
from karu.testing._fakes import InstalledFake, swap_interceptor

__all__ = ["MailFake"]


def _message_has_to(message: Message, email: str) -> bool:
    target = email.strip().lower()
    return any(addr.email.lower() == target for addr in (*message.to, *message.cc, *message.bcc))


class _MailView:
    """What predicates receive: the built ``Message`` fields plus the original mailable's own.

    ``view.subject`` / ``view.to`` read the resolved ``Message`` (so they work for a plain
    ``Email()`` builder, where ``subject`` is otherwise a method); attributes the message lacks
    fall through to the mailable (``view.order`` on a ``Mailable`` subclass).
    ``isinstance(view, MyMailable)`` still works. ``view.message`` / ``view.mailable`` expose both.
    """

    __slots__ = ("mailable", "message")

    def __init__(self, mailable: Any, message: Message) -> None:
        object.__setattr__(self, "mailable", mailable)
        object.__setattr__(self, "message", message)

    @property
    def __class__(self) -> type:  # type: ignore[override]
        return type(self.mailable)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if hasattr(self.message, name):
            return getattr(self.message, name)
        return getattr(self.mailable, name)

    def has_to(self, email: str) -> bool:
        """Return True if ``email`` is in the message's To, CC, or BCC recipients."""
        return _message_has_to(self.message, email)

    def __repr__(self) -> str:
        return f"<mail {self.message.subject!r} to={[a.email for a in self.message.to]}>"


@dataclass(frozen=True, slots=True)
class _Recorded:
    mailable: Any
    message: Message

    def is_a(self, mailable_cls: type[Any]) -> bool:
        return mailable_cls is Message or isinstance(self.mailable, mailable_cls)

    def read(self, mailable_cls: type[Any] | None) -> Any:
        return self.message if mailable_cls is Message else self.mailable


def _select(
    recorded: list[_Recorded],
    cls_or_pred: type[Any] | Callable[[Any], bool] | None,
    predicate: Callable[[Any], bool] | None = None,
    to: str | None = None,
) -> list[_Recorded]:
    """Return the entries that match a class or predicate, a second predicate and a recipient."""
    if cls_or_pred is not None and not callable(cls_or_pred):
        raise TypeError("Expected a mailable class, a callable predicate, or None.")
    found = recorded
    if isinstance(cls_or_pred, type):
        found = [e for e in found if e.is_a(cls_or_pred)]
    elif cls_or_pred is not None:
        found = [e for e in found if cls_or_pred(_MailView(e.mailable, e.message))]
    if predicate is not None:
        found = [e for e in found if predicate(_MailView(e.mailable, e.message))]
    if to is not None:
        found = [e for e in found if _message_has_to(e.message, to)]
    return found


def _describe(
    cls_or_pred: type[Any] | Callable[[Any], bool] | None,
    predicate: Callable[[Any], bool] | None = None,
    to: str | None = None,
) -> str:
    is_class = isinstance(cls_or_pred, type)
    label = f"mailable {cls_or_pred.__qualname__}" if is_class else "an email"
    if predicate is not None or (cls_or_pred is not None and not is_class):
        label += " matching predicate"
    return label if to is None else f"{label} to {to!r}"


def _parse_times_args(
    method: str, mailable_cls_or_count: type[Any] | int, count: int | None
) -> tuple[type[Any] | None, int]:
    if isinstance(mailable_cls_or_count, int) and not isinstance(mailable_cls_or_count, bool):
        if count is not None:
            raise TypeError(f"{method}(count) takes a single count; pass (cls, count) to filter.")
        return None, mailable_cls_or_count
    if not isinstance(mailable_cls_or_count, type):
        raise TypeError(f"{method}() expects a mailable class or an int count.")
    if count is None:
        raise TypeError(f"{method}(cls, count) requires a count.")
    if isinstance(count, bool) or not isinstance(count, int):
        raise TypeError(f"{method}(cls, count) expects an int count.")
    return mailable_cls_or_count, count


class MailFake(InstalledFake):
    """Record mail sent or queued on a single Mailer without invoking transports."""

    reads = ("sent", "queued", "sent_messages", "queued_messages")

    def __init__(self, mailer: Mailer) -> None:
        super().__init__(partial(swap_interceptor, mailer), self._intercept)
        self._sent: list[_Recorded] = []
        self._queued: list[_Recorded] = []

    def _intercept(self, kind: str, data: dict[str, Any]) -> None:
        recorded = self._queued if kind == "queue" else self._sent
        recorded.append(_Recorded(data["mailable"], data["message"]))

    def sent_messages(self) -> list[Message]:
        """Return resolved Message objects for all intercepted sends."""
        return self.sent(Message)

    def queued_messages(self) -> list[Message]:
        """Return resolved Message objects for all intercepted queues."""
        return self.queued(Message)

    def sent(self, mailable_cls: type[Any] | None = None) -> list[Any]:
        """Return intercepted sent mailables/emails, optionally filtered by class."""
        return [e.read(mailable_cls) for e in _select(self._sent, mailable_cls)]

    def queued(self, mailable_cls: type[Any] | None = None) -> list[Any]:
        """Return intercepted queued mailables/emails, optionally filtered by class."""
        return [e.read(mailable_cls) for e in _select(self._queued, mailable_cls)]

    def assert_sent(
        self,
        mailable_cls_or_pred: type[Any] | Callable[[Any], bool] | None = None,
        predicate: Callable[[Any], bool] | None = None,
        *,
        to: str | None = None,
    ) -> None:
        """Assert at least one matching mail was sent."""
        if not _select(self._sent, mailable_cls_or_pred, predicate, to):
            what = _describe(mailable_cls_or_pred, predicate, to)
            raise AssertionError(f"Expected {what} to be sent, but none were.")

    @overload
    def assert_sent_times(self, mailable_cls_or_count: int, count: None = None) -> None: ...

    @overload
    def assert_sent_times(self, mailable_cls_or_count: type[Any], count: int) -> None: ...

    def assert_sent_times(
        self, mailable_cls_or_count: type[Any] | int, count: int | None = None
    ) -> None:
        """Assert exactly N mails were sent: ``(cls, n)`` for a class, or ``(n)`` for any."""
        mailable_cls, expected = _parse_times_args(
            "assert_sent_times", mailable_cls_or_count, count
        )
        actual = len(self.sent(mailable_cls))
        if actual != expected:
            what = _describe(mailable_cls)
            raise AssertionError(f"Expected {what} to be sent {expected} time(s), got {actual}.")

    def assert_not_sent(
        self,
        mailable_cls: type[Any] | None = None,
        *,
        to: str | None = None,
    ) -> None:
        """Assert no matching mail was sent (filtered by class and/or ``to=`` recipient)."""
        if mailable_cls is None and to is None:
            raise TypeError("assert_not_sent() requires a mailable class or to= recipient.")
        matches = _select(self._sent, mailable_cls, to=to)
        if matches:
            what = _describe(mailable_cls, to=to)
            raise AssertionError(f"Expected {what} not to be sent, but saw {len(matches)}.")

    def assert_nothing_sent(self) -> None:
        """Assert no emails were sent (queued mail is ignored; see assert_nothing_outgoing)."""
        if self._sent:
            raise AssertionError(f"Expected nothing to be sent, but saw {len(self._sent)}.")

    def assert_nothing_outgoing(self) -> None:
        """Assert no emails were sent *or* queued."""
        if self._sent or self._queued:
            raise AssertionError(
                f"Expected nothing outgoing, but saw {len(self._sent)} sent "
                f"and {len(self._queued)} queued."
            )

    def assert_queued(
        self,
        mailable_cls_or_pred: type[Any] | Callable[[Any], bool] | None = None,
        predicate: Callable[[Any], bool] | None = None,
        *,
        to: str | None = None,
    ) -> None:
        """Assert at least one matching mail was queued (class, predicate, or neither)."""
        if not _select(self._queued, mailable_cls_or_pred, predicate, to):
            what = _describe(mailable_cls_or_pred, predicate, to)
            raise AssertionError(f"Expected {what} to be queued, but none were.")

    @overload
    def assert_queued_times(self, mailable_cls_or_count: int, count: None = None) -> None: ...

    @overload
    def assert_queued_times(self, mailable_cls_or_count: type[Any], count: int) -> None: ...

    def assert_queued_times(
        self, mailable_cls_or_count: type[Any] | int, count: int | None = None
    ) -> None:
        """Assert exactly N mails were queued: ``(cls, n)`` for a class, or ``(n)`` for any."""
        mailable_cls, expected = _parse_times_args(
            "assert_queued_times", mailable_cls_or_count, count
        )
        actual = len(self.queued(mailable_cls))
        if actual != expected:
            what = _describe(mailable_cls)
            raise AssertionError(f"Expected {what} to be queued {expected} time(s), got {actual}.")

    def assert_not_queued(self, mailable_cls: type[Any]) -> None:
        """Assert no instance of ``mailable_cls`` was queued."""
        matches = self.queued(mailable_cls)
        if matches:
            what = _describe(mailable_cls)
            raise AssertionError(f"Expected {what} not to be queued, but saw {len(matches)}.")

    def assert_nothing_queued(self) -> None:
        """Assert no emails were queued."""
        if self._queued:
            raise AssertionError(f"Expected nothing to be queued, but saw {len(self._queued)}.")

    def assert_sent_to(self, email: str) -> None:
        """Assert at least one sent Message targeted ``email`` (to, cc, or bcc)."""
        self.assert_sent(to=email)

    def assert_queued_to(self, email: str) -> None:
        """Assert at least one queued Message targeted ``email`` (to, cc, or bcc)."""
        self.assert_queued(to=email)
