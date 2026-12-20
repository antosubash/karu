"""Mail message types and header-injection safety guards."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from typing import Any

from karu._internal.errors import KaruError

__all__ = [
    "Address",
    "Attachment",
    "MailError",
    "Message",
    "coerce_address",
    "guard_header",
]

_FORBIDDEN_HEADER_CHARS = ("\r", "\n", "\x00")


class MailError(KaruError):
    """Raised when mail construction, serialization, or transport delivery fails."""


def guard_header(value: str, field_name: str = "header") -> str:
    """Reject CR, LF, and NUL bytes to prevent SMTP/MIME header injection."""
    if not isinstance(value, str):
        raise ValueError(f"Mail {field_name} must be a string.")
    for ch in _FORBIDDEN_HEADER_CHARS:
        if ch in value:
            raise ValueError(f"Mail {field_name} contains forbidden control character {ch!r}.")
    return value


@dataclass(frozen=True, slots=True)
class Address:
    """Validated email address with optional display name."""

    email: str
    name: str = ""

    def __post_init__(self) -> None:
        raw_email = guard_header(self.email, "address")
        cleaned = raw_email.strip()
        if not cleaned or "@" not in cleaned:
            raise ValueError(f"Invalid email address: {self.email!r}.")
        local, _, domain = cleaned.partition("@")
        if not local or not domain or "@" in domain:
            raise ValueError(f"Invalid email address: {self.email!r}.")
        object.__setattr__(self, "email", cleaned)
        raw_name = guard_header(self.name, "display name")
        object.__setattr__(self, "name", raw_name.strip())

    def format(self) -> str:
        return formataddr((self.name, self.email)) if self.name else self.email

    def to_json_dict(self) -> dict[str, str]:
        return {"email": self.email, "name": self.name}

    @classmethod
    def from_json_dict(cls, data: Mapping[str, Any]) -> Address:
        return cls(email=str(data.get("email", "")), name=str(data.get("name", "")))


def coerce_address(value: Address | str, name: str = "") -> Address:
    """Convert a string or Address into a validated Address instance."""
    if isinstance(value, Address):
        if name:
            return Address(email=value.email, name=name)
        return value
    guard_header(value, "address")
    if name:
        return Address(email=value, name=name)
    parsed_name, parsed_email = parseaddr(value)
    if parsed_email and "@" in parsed_email:
        return Address(email=parsed_email, name=parsed_name)
    return Address(email=value, name="")


@dataclass(frozen=True, slots=True)
class Attachment:
    """Validated email attachment (regular or inline CID)."""

    filename: str
    content: bytes
    content_type: str = "application/octet-stream"
    inline: bool = False
    content_id: str | None = None

    def __post_init__(self) -> None:
        fname = guard_header(self.filename, "attachment filename").strip()
        if not fname:
            raise ValueError("Attachment filename must be non-empty.")
        object.__setattr__(self, "filename", fname)
        if not isinstance(self.content, (bytes, bytearray)):
            raise ValueError("Attachment content must be bytes.")
        object.__setattr__(self, "content", bytes(self.content))
        ctype = guard_header(self.content_type, "attachment content_type").strip()
        if not ctype:
            ctype = "application/octet-stream"
        object.__setattr__(self, "content_type", ctype)
        if self.content_id is not None:
            cid = guard_header(self.content_id, "attachment content_id").strip()
            object.__setattr__(self, "content_id", cid or None)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "content_b64": base64.b64encode(self.content).decode("ascii"),
            "content_type": self.content_type,
            "inline": self.inline,
            "content_id": self.content_id,
        }

    @classmethod
    def from_json_dict(cls, data: Mapping[str, Any]) -> Attachment:
        raw_b64 = str(data.get("content_b64", ""))
        content = base64.b64decode(raw_b64.encode("ascii"), validate=True)
        cid_raw = data.get("content_id")
        return cls(
            filename=str(data.get("filename", "")),
            content=content,
            content_type=str(data.get("content_type", "application/octet-stream")),
            inline=bool(data.get("inline", False)),
            content_id=str(cid_raw) if cid_raw is not None else None,
        )


def _split_mime(content_type: str) -> tuple[str, str]:
    main, sep, sub = content_type.partition("/")
    if not sep or not main or not sub:
        return "application", "octet-stream"
    return main.strip(), sub.strip().split(";", 1)[0].strip()


def _format_cid(cid: str) -> str:
    stripped = cid.strip()
    if stripped.startswith("<") and stripped.endswith(">"):
        return stripped
    return f"<{stripped}>"


@dataclass(frozen=True, slots=True)
class Message:
    """Immutable, validated, JSON-serializable mail message ready for transport."""

    from_address: Address
    to: tuple[Address, ...] = ()
    cc: tuple[Address, ...] = ()
    bcc: tuple[Address, ...] = ()
    reply_to: Address | None = None
    subject: str = ""
    text: str | None = None
    html: str | None = None
    attachments: tuple[Attachment, ...] = ()
    headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "subject", guard_header(self.subject, "subject"))
        clean_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            gk = guard_header(k, "header name").strip()
            if not gk:
                raise ValueError("Mail header name must be non-empty.")
            gv = guard_header(v, f"header value ({gk})")
            clean_headers[gk] = gv
        object.__setattr__(self, "headers", clean_headers)

    def all_recipients(self) -> tuple[str, ...]:
        """Return all SMTP envelope recipient email addresses (to + cc + bcc)."""
        return tuple(addr.email for addr in (*self.to, *self.cc, *self.bcc))

    def to_email_message(self) -> EmailMessage:
        """Build a stdlib EmailMessage (multipart/alternative + related/attachments)."""
        msg = EmailMessage()
        msg["From"] = self.from_address.format()
        if self.to:
            msg["To"] = ", ".join(a.format() for a in self.to)
        if self.cc:
            msg["Cc"] = ", ".join(a.format() for a in self.cc)
        if self.reply_to is not None:
            msg["Reply-To"] = self.reply_to.format()
        msg["Subject"] = self.subject
        for name, value in self.headers.items():
            msg[name] = value

        html_part: EmailMessage | None = None
        if self.text is not None and self.html is not None:
            msg.set_content(self.text)
            msg.add_alternative(self.html, subtype="html")
            payload = msg.get_payload()
            if isinstance(payload, list) and payload and isinstance(payload[-1], EmailMessage):
                html_part = payload[-1]
        elif self.html is not None:
            msg.set_content(self.html, subtype="html")
            html_part = msg
        else:
            msg.set_content(self.text if self.text is not None else "")

        for att in self.attachments:
            maintype, subtype = _split_mime(att.content_type)
            if att.inline and att.content_id and html_part is not None:
                html_part.add_related(
                    att.content,
                    maintype=maintype,
                    subtype=subtype,
                    cid=_format_cid(att.content_id),
                    filename=att.filename,
                    disposition="inline",
                )
            else:
                kwargs: dict[str, Any] = {
                    "maintype": maintype,
                    "subtype": subtype,
                    "filename": att.filename,
                }
                if att.inline:
                    kwargs["disposition"] = "inline"
                    if att.content_id:
                        kwargs["cid"] = _format_cid(att.content_id)
                msg.add_attachment(att.content, **kwargs)
        return msg

    def to_json_dict(self) -> dict[str, Any]:
        """Serialize this message to a strict JSON-compatible dict (base64 attachments)."""
        return {
            "from_address": self.from_address.to_json_dict(),
            "to": [a.to_json_dict() for a in self.to],
            "cc": [a.to_json_dict() for a in self.cc],
            "bcc": [a.to_json_dict() for a in self.bcc],
            "reply_to": self.reply_to.to_json_dict() if self.reply_to is not None else None,
            "subject": self.subject,
            "text": self.text,
            "html": self.html,
            "attachments": [a.to_json_dict() for a in self.attachments],
            "headers": dict(self.headers),
        }

    @classmethod
    def from_json_dict(cls, data: Mapping[str, Any]) -> Message:
        """Reconstruct a validated Message from a JSON dict produced by to_json_dict()."""
        reply_raw = data.get("reply_to")
        headers_raw = data.get("headers") or {}
        return cls(
            from_address=Address.from_json_dict(data["from_address"]),
            to=tuple(Address.from_json_dict(x) for x in data.get("to", ())),
            cc=tuple(Address.from_json_dict(x) for x in data.get("cc", ())),
            bcc=tuple(Address.from_json_dict(x) for x in data.get("bcc", ())),
            reply_to=Address.from_json_dict(reply_raw) if reply_raw is not None else None,
            subject=str(data.get("subject", "")),
            text=data.get("text"),
            html=data.get("html"),
            attachments=tuple(Attachment.from_json_dict(x) for x in data.get("attachments", ())),
            headers={str(k): str(v) for k, v in headers_raw.items()},
        )
