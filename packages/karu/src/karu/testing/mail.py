"""Instance-scoped MailFake helper for asserting sent and queued mail in tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

from karu.mail.manager import Mailer, MailInterceptorFn
from karu.mail.message import Message

__all__ = ["MailFake"]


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
        target = email.strip().lower()
        return any(
            addr.email.lower() == target
            for addr in (*self.message.to, *self.message.cc, *self.message.bcc)
        )

    def __repr__(self) -> str:
        return f"<mail {self.message.subject!r} to={[a.email for a in self.message.to]}>"


class MailFake:
    """Record mail sent or queued on a single Mailer without invoking transports."""

    def __init__(self, mailer: Mailer) -> None:
        self._mailer = mailer
        self._previous_stack: list[MailInterceptorFn | None] = []
        self._sent: list[tuple[Any, Message, str]] = []
        self._queued: list[tuple[Any, Message, str, str | None]] = []

    def __enter__(self) -> Self:
        self._previous_stack.append(self._mailer.interceptor)
        self._mailer.set_interceptor(self._intercept)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._previous_stack:
            self._mailer.set_interceptor(self._previous_stack.pop())

    def _intercept(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "send":
            self._sent.append((data["mailable"], data["message"], str(data["mailer"])))
        elif kind == "queue":
            self._queued.append(
                (data["mailable"], data["message"], str(data["mailer"]), data.get("queue"))
            )

    def sent_messages(self) -> list[Message]:
        """Return resolved Message objects for all intercepted sends."""
        return [msg for _, msg, _ in self._sent]

    def queued_messages(self) -> list[Message]:
        """Return resolved Message objects for all intercepted queues."""
        return [msg for _, msg, _, _ in self._queued]

    def sent(self, mailable_cls: type[Any] | None = None) -> list[Any]:
        """Return intercepted sent mailables/emails, optionally filtered by class."""
        if mailable_cls is None:
            return [obj for obj, _, _ in self._sent]
        if mailable_cls is Message:
            return [msg for _, msg, _ in self._sent]
        return [obj for obj, _, _ in self._sent if isinstance(obj, mailable_cls)]

    def queued(self, mailable_cls: type[Any] | None = None) -> list[Any]:
        """Return intercepted queued mailables/emails, optionally filtered by class."""
        if mailable_cls is None:
            return [obj for obj, _, _, _ in self._queued]
        if mailable_cls is Message:
            return [msg for _, msg, _, _ in self._queued]
        return [obj for obj, _, _, _ in self._queued if isinstance(obj, mailable_cls)]

    def assert_sent(
        self,
        mailable_cls_or_pred: type[Any] | Callable[[Any], bool] | None = None,
        predicate: Callable[[Any], bool] | None = None,
        *,
        to: str | None = None,
    ) -> None:
        """Assert at least one matching mail was sent."""
        if (
            mailable_cls_or_pred is not None
            and not isinstance(mailable_cls_or_pred, type)
            and not callable(mailable_cls_or_pred)
        ):
            raise TypeError("assert_sent() expects a class, callable predicate, or None.")
        if not self._sent and mailable_cls_or_pred is None and predicate is None and to is None:
            raise AssertionError("Expected at least one email to be sent, but none were.")
        entries = [(obj, _MailView(obj, msg)) for obj, msg, _ in self._sent]
        if isinstance(mailable_cls_or_pred, type):
            entries = [e for e in entries if isinstance(e[0], mailable_cls_or_pred)]
        elif callable(mailable_cls_or_pred):
            entries = [e for e in entries if mailable_cls_or_pred(e[1])]
        if predicate is not None:
            entries = [e for e in entries if predicate(e[1])]
        if to is not None:
            entries = [e for e in entries if e[1].has_to(to)]
        if not entries:
            name = (
                f"mailable {mailable_cls_or_pred.__qualname__}"
                if isinstance(mailable_cls_or_pred, type)
                else "a sent email"
            )
            parts: list[str] = []
            if predicate is not None or (
                mailable_cls_or_pred is not None and not isinstance(mailable_cls_or_pred, type)
            ):
                parts.append("matching predicate")
            if to is not None:
                parts.append(f"to {to!r}")
            detail = (" " + " ".join(parts)) if parts else ""
            raise AssertionError(f"Expected {name}{detail} to be sent.")

    def assert_sent_times(self, mailable_cls: type[Any], count: int) -> None:
        """Assert exactly ``count`` instances of ``mailable_cls`` were sent."""
        actual = len(self.sent(mailable_cls))
        if actual != count:
            raise AssertionError(
                f"Expected mailable {mailable_cls.__qualname__} to be sent "
                f"{count} time(s), got {actual}."
            )

    def assert_not_sent(
        self,
        mailable_cls: type[Any] | None = None,
        *,
        to: str | None = None,
    ) -> None:
        """Assert no matching mail was sent (filtered by class and/or ``to=`` recipient)."""
        if mailable_cls is None and to is None:
            raise TypeError("assert_not_sent() requires a mailable class or to= recipient.")
        matches = [
            obj
            for obj, msg, _ in self._sent
            if (mailable_cls is None or isinstance(obj, mailable_cls))
            and (to is None or _MailView(obj, msg).has_to(to))
        ]
        if matches:
            label = f"mailable {mailable_cls.__qualname__}" if mailable_cls is not None else "email"
            target = f" to {to!r}" if to is not None else ""
            raise AssertionError(
                f"Expected {label}{target} not to be sent, but saw {len(matches)}."
            )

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
    ) -> None:
        """Assert at least one matching mail was queued (class, predicate, or neither)."""
        entries = [(obj, _MailView(obj, msg)) for obj, msg, _, _ in self._queued]
        if mailable_cls_or_pred is None:
            matches = entries
        elif isinstance(mailable_cls_or_pred, type):
            matches = [e for e in entries if isinstance(e[0], mailable_cls_or_pred)]
        elif callable(mailable_cls_or_pred):
            matches = [e for e in entries if mailable_cls_or_pred(e[1])]
        else:
            raise TypeError("assert_queued() expects a class, callable predicate, or None.")
        if predicate is not None:
            matches = [e for e in matches if predicate(e[1])]
        if not matches:
            name = (
                mailable_cls_or_pred.__qualname__
                if isinstance(mailable_cls_or_pred, type)
                else "mail"
            )
            filtered = predicate is not None or not (
                mailable_cls_or_pred is None or isinstance(mailable_cls_or_pred, type)
            )
            detail = " matching predicate" if filtered else ""
            raise AssertionError(f"Expected {name}{detail} to be queued, but none were.")

    def assert_queued_times(
        self, mailable_cls_or_count: type[Any] | int, count: int | None = None
    ) -> None:
        """Assert exactly N mails were queued: ``(cls, n)`` for a class, or ``(n)`` for any."""
        if isinstance(mailable_cls_or_count, int):
            actual, label = len(self.queued()), "mail"
            expected = mailable_cls_or_count
        else:
            if count is None:
                raise TypeError("assert_queued_times(cls, count) requires a count.")
            actual, label = (
                len(self.queued(mailable_cls_or_count)),
                mailable_cls_or_count.__qualname__,
            )
            expected = count
        if actual != expected:
            raise AssertionError(f"Expected {label} to be queued {expected} time(s), got {actual}.")

    def assert_not_queued(self, mailable_cls: type[Any]) -> None:
        """Assert no instance of ``mailable_cls`` was queued."""
        matches = self.queued(mailable_cls)
        if matches:
            raise AssertionError(
                f"Expected mailable {mailable_cls.__qualname__} not to be queued, "
                f"but saw {len(matches)}."
            )

    def assert_nothing_queued(self) -> None:
        """Assert no emails were queued."""
        if self._queued:
            raise AssertionError(f"Expected nothing to be queued, but saw {len(self._queued)}.")

    def assert_sent_to(self, email: str) -> None:
        """Assert at least one sent Message targeted ``email`` (to, cc, or bcc)."""
        target = email.strip().lower()
        for _, message, _ in self._sent:
            recipients = {addr.email.lower() for addr in (*message.to, *message.cc, *message.bcc)}
            if target in recipients:
                return
        raise AssertionError(f"Expected an email to be sent to {email!r}.")

    def assert_queued_to(self, email: str) -> None:
        """Assert at least one queued Message targeted ``email`` (to, cc, or bcc)."""
        target = email.strip().lower()
        for _, message, _, _ in self._queued:
            recipients = {addr.email.lower() for addr in (*message.to, *message.cc, *message.bcc)}
            if target in recipients:
                return
        raise AssertionError(f"Expected an email to be queued to {email!r}.")
