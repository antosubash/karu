"""Per-App Mailer manager, PendingMail fluent API, and allowlisted SendMailJob."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

from karu._internal.scope import require_app
from karu.mail.builder import Email, Mailable
from karu.mail.message import Address, MailError, Message, coerce_address
from karu.mail.transports import Transport

type MailInterceptorFn = Callable[[str, dict[str, Any]], Any]

__all__ = [
    "MailInterceptorFn",
    "MailSent",
    "Mailer",
    "PendingMail",
    "SendMailJob",
]


@dataclass(frozen=True, slots=True)
class MailSent:
    """Dispatched after a mail message is delivered through a transport.

    Carries metadata only (no raw text/HTML bodies) so password reset tokens and signed links
    are never persisted by listeners.
    """

    subject: str
    to: tuple[str, ...]
    from_address: str
    mailer: str
    has_html: bool = False
    has_text: bool = False


async def _emit_mail_sent(message: Message, mailer: str) -> None:
    from karu._internal.scope import current_app

    app = current_app()
    events = getattr(app, "events", None)
    if events is None or not events.has_listeners(MailSent):
        return
    try:
        await events.dispatch(
            MailSent(
                subject=message.subject,
                to=tuple(a.email for a in message.to),
                from_address=message.from_address.email,
                mailer=mailer,
                has_html=bool(message.html),
                has_text=bool(message.text),
            )
        )
    except Exception as exc:
        reporter = getattr(app, "error_reporter", None)
        if reporter is not None:
            await reporter.report(exc, phase="mail.event")


@dataclass(slots=True)
class SendMailJob:
    """Allowlisted JSON-only queue job that delivers a serialized mail Message."""

    __karu_job_name__ = "karu.mail.send"
    tries = 3
    backoff = (1.0, 5.0, 30.0)
    after_commit = True

    payload: dict[str, Any]
    mailer: str | None = None

    async def handle(self) -> None:
        app = require_app("karu.mail.send")
        message = Message.from_json_dict(self.payload)
        await app.mail.send_message(message, mailer=self.mailer)


def _unwrap_email(mailable_or_email: Mailable | Email) -> Email:
    if isinstance(mailable_or_email, Email):
        return mailable_or_email
    if isinstance(mailable_or_email, Mailable):
        built = mailable_or_email.build()
        if not isinstance(built, Email):
            raise MailError(
                f"Mailable {type(mailable_or_email).__qualname__}.build() must return an Email."
            )
        return built
    raise TypeError(f"Expected Email or Mailable, got {type(mailable_or_email).__qualname__}.")


class PendingMail:
    """Fluent recipient builder returned by ``mailer.to(...)``."""

    def __init__(self, mailer: Mailer, to: Sequence[Address | str]) -> None:
        self._mailer = mailer
        self._to: list[Address] = [coerce_address(a) for a in to]
        self._cc: list[Address] = []
        self._bcc: list[Address] = []
        self._mailer_name: str | None = None

    def cc(self, *addresses: Address | str) -> Self:
        self._cc.extend(coerce_address(a) for a in addresses)
        return self

    def bcc(self, *addresses: Address | str) -> Self:
        self._bcc.extend(coerce_address(a) for a in addresses)
        return self

    def mailer(self, name: str) -> Self:
        self._mailer_name = name
        return self

    async def send(self, mailable_or_email: Mailable | Email) -> Message:
        return await self._mailer.send(
            mailable_or_email,
            mailer=self._mailer_name,
            to=tuple(self._to),
            cc=tuple(self._cc),
            bcc=tuple(self._bcc),
        )

    async def queue(
        self,
        mailable_or_email: Mailable | Email,
        *,
        queue: str | None = None,
    ) -> Any:
        return await self._mailer.queue(
            mailable_or_email,
            queue=queue,
            mailer=self._mailer_name,
            to=tuple(self._to),
            cc=tuple(self._cc),
            bcc=tuple(self._bcc),
        )


class Mailer:
    """Per-application mail manager holding named transports (zero global state)."""

    def __init__(
        self,
        transports: Mapping[str, Transport] | None = None,
        *,
        default: str = "log",
        default_from: Address | None = None,
        from_resolver: Callable[[], Any] | None = None,
        views: Any = None,
        queue_resolver: Callable[[], Any] | None = None,
    ) -> None:
        self._transports: dict[str, Transport] = dict(transports) if transports else {}
        self._default = default
        self.default_from: Address = (
            default_from
            if default_from is not None
            else Address(email="noreply@example.com", name="Karu")
        )
        self._from_resolver = from_resolver
        self.views = views
        self._queue_resolver = queue_resolver
        self.interceptor: MailInterceptorFn | None = None

    @property
    def queue_manager(self) -> Any:
        return self._queue_resolver() if self._queue_resolver is not None else None

    @property
    def default_name(self) -> str:
        return self._default

    def set_interceptor(self, fn: MailInterceptorFn | None) -> None:
        """Install or clear an instance-scoped interceptor (used by MailFake)."""
        self.interceptor = fn

    def register(self, name: str, transport: Transport, *, default: bool = False) -> None:
        if not name or not name.strip():
            raise MailError("Mailer transport name must be non-empty.")
        self._transports[name] = transport
        if default:
            self._default = name

    def names(self) -> tuple[str, ...]:
        return tuple(self._transports)

    def has(self, name: str) -> bool:
        return name in self._transports

    def use(self, name: str | None = None) -> Transport:
        target = self._default if name is None else name
        found = self._transports.get(target)
        if found is None:
            raise MailError(f"Mailer transport {target!r} is not configured.")
        return found

    def to(self, *addresses: Address | str) -> PendingMail:
        return PendingMail(self, addresses)

    def resolve(
        self,
        mailable_or_email: Mailable | Email,
        *,
        to: Sequence[Address | str] = (),
        cc: Sequence[Address | str] = (),
        bcc: Sequence[Address | str] = (),
        default_from: Address | None = None,
    ) -> Message:
        """Build and render a Mailable or Email into an immutable Message."""
        email = _unwrap_email(mailable_or_email)
        return email.to_message(
            default_from=self.default_from if default_from is None else default_from,
            views=self.views,
            extra_to=tuple(coerce_address(a) for a in to),
            extra_cc=tuple(coerce_address(a) for a in cc),
            extra_bcc=tuple(coerce_address(a) for a in bcc),
        )

    async def _resolve_default_from(self) -> Address:
        if self._from_resolver is None:
            return self.default_from
        resolved: Address = await self._from_resolver()
        return resolved

    def render(self, mailable_or_email: Mailable | Email) -> str:
        """Render a Mailable or Email and return its HTML body (falling back to text)."""
        message = self.resolve(mailable_or_email)
        if message.html is not None:
            return message.html
        return message.text or ""

    async def send_message(
        self,
        message: Message,
        *,
        mailer: str | None = None,
        _mailable: Any = None,
    ) -> Message:
        """Deliver an already-resolved Message directly to the selected transport."""
        target = self._default if mailer is None else mailer
        if self.interceptor is not None:
            self.interceptor(
                "send",
                {
                    "mailable": message if _mailable is None else _mailable,
                    "message": message,
                    "mailer": target,
                },
            )
            return message
        transport = self.use(target)
        await transport.send(message)
        await _emit_mail_sent(message, target)
        return message

    async def send(
        self,
        mailable_or_email: Mailable | Email,
        *,
        mailer: str | None = None,
        to: Sequence[Address | str] = (),
        cc: Sequence[Address | str] = (),
        bcc: Sequence[Address | str] = (),
    ) -> Message:
        """Resolve and deliver a Mailable or Email through the selected transport."""
        default_from = await self._resolve_default_from()
        message = self.resolve(mailable_or_email, to=to, cc=cc, bcc=bcc, default_from=default_from)
        target = self._default if mailer is None else mailer
        return await self.send_message(message, mailer=target, _mailable=mailable_or_email)

    async def queue(
        self,
        mailable_or_email: Mailable | Email,
        *,
        queue: str | None = None,
        mailer: str | None = None,
        to: Sequence[Address | str] = (),
        cc: Sequence[Address | str] = (),
        bcc: Sequence[Address | str] = (),
    ) -> Any:
        """Resolve a Mailable or Email and enqueue an allowlisted JSON SendMailJob."""
        default_from = await self._resolve_default_from()
        message = self.resolve(mailable_or_email, to=to, cc=cc, bcc=bcc, default_from=default_from)
        target = self._default if mailer is None else mailer
        if self.interceptor is not None:
            self.interceptor(
                "queue",
                {
                    "mailable": mailable_or_email,
                    "message": message,
                    "mailer": target,
                    "queue": queue,
                },
            )
            return None
        manager = self.queue_manager
        if manager is None:
            raise MailError("Cannot queue mail because no QueueManager is configured on Mailer.")
        if not manager.registry.is_registered(SendMailJob.__karu_job_name__):
            manager.register_job(SendMailJob)
        job_obj = SendMailJob(payload=message.to_json_dict(), mailer=target)
        return await manager.dispatch(job_obj, queue=queue)
