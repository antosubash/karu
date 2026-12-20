"""Fluent Email builder and Mailable protocol."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, Self, runtime_checkable

from karu.mail.message import (
    Address,
    Attachment,
    MailError,
    Message,
    coerce_address,
    guard_header,
)

__all__ = ["Email", "Mailable"]


class Email:
    """Fluent builder for composing outbound email messages."""

    def __init__(self) -> None:
        self._from: Address | None = None
        self._to: list[Address] = []
        self._cc: list[Address] = []
        self._bcc: list[Address] = []
        self._reply_to: Address | None = None
        self._subject: str = ""
        self._text: str | None = None
        self._html: str | None = None
        self._view_template: str | None = None
        self._view_data: dict[str, Any] = {}
        self._text_view_template: str | None = None
        self._text_view_data: dict[str, Any] = {}
        self._attachments: list[Attachment] = []
        self._headers: dict[str, str] = {}

    def from_(self, address: Address | str, name: str = "") -> Self:
        self._from = coerce_address(address, name)
        return self

    def to(self, *addresses: Address | str) -> Self:
        for addr in addresses:
            self._to.append(coerce_address(addr))
        return self

    def cc(self, *addresses: Address | str) -> Self:
        for addr in addresses:
            self._cc.append(coerce_address(addr))
        return self

    def bcc(self, *addresses: Address | str) -> Self:
        for addr in addresses:
            self._bcc.append(coerce_address(addr))
        return self

    def reply_to(self, address: Address | str, name: str = "") -> Self:
        self._reply_to = coerce_address(address, name)
        return self

    def subject(self, value: str) -> Self:
        self._subject = guard_header(value, "subject")
        return self

    def text(self, body: str) -> Self:
        self._text = body
        return self

    def html(self, body: str) -> Self:
        self._html = body
        return self

    def view(self, template: str, data: Mapping[str, Any] | None = None) -> Self:
        self._view_template = template
        self._view_data = dict(data) if data is not None else {}
        return self

    def text_view(self, template: str, data: Mapping[str, Any] | None = None) -> Self:
        self._text_view_template = template
        self._text_view_data = dict(data) if data is not None else {}
        return self

    def attach(
        self,
        filename: str,
        content: bytes | str,
        content_type: str = "application/octet-stream",
        *,
        inline: bool = False,
        content_id: str | None = None,
    ) -> Self:
        raw = content.encode("utf-8") if isinstance(content, str) else content
        self._attachments.append(
            Attachment(
                filename=filename,
                content=raw,
                content_type=content_type,
                inline=inline,
                content_id=content_id,
            )
        )
        return self

    def header(self, name: str, value: str) -> Self:
        clean_name = guard_header(name, "header name").strip()
        if not clean_name:
            raise ValueError("Mail header name must be non-empty.")
        self._headers[clean_name] = guard_header(value, f"header value ({clean_name})")
        return self

    def to_message(
        self,
        *,
        default_from: Address,
        views: Any = None,
        extra_to: Sequence[Address] = (),
        extra_cc: Sequence[Address] = (),
        extra_bcc: Sequence[Address] = (),
    ) -> Message:
        """Finalize this Email builder into an immutable Message."""
        html_body = self._html
        if self._view_template is not None:
            if views is None:
                raise MailError(
                    f"Email view {self._view_template!r} requested, "
                    "but no ViewEngine is configured."
                )
            html_body = str(views.render(self._view_template, self._view_data))
        text_body = self._text
        if self._text_view_template is not None:
            if views is None:
                raise MailError(
                    f"Email text view {self._text_view_template!r} requested, "
                    "but no ViewEngine is configured."
                )
            text_body = str(views.render(self._text_view_template, self._text_view_data))
        return Message(
            from_address=self._from if self._from is not None else default_from,
            to=(*self._to, *extra_to),
            cc=(*self._cc, *extra_cc),
            bcc=(*self._bcc, *extra_bcc),
            reply_to=self._reply_to,
            subject=self._subject,
            text=text_body,
            html=html_body,
            attachments=tuple(self._attachments),
            headers=dict(self._headers),
        )


@runtime_checkable
class Mailable(Protocol):
    """Object that builds an Email when sent, queued, or rendered."""

    def build(self) -> Email: ...
