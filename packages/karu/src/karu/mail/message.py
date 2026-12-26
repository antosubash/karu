"""Mail message types and header-injection safety guards."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.errors import MessageError, NonASCIILocalPartDefect
from email.headerregistry import Address as ParsedAddress
from email.headerregistry import BaseHeader, HeaderRegistry, UnstructuredHeader
from email.message import EmailMessage
from email.policy import EmailPolicy
from email.utils import make_msgid, parseaddr, quote
from functools import cache
from typing import Annotated, Any

from pydantic import Base64Encoder, EncodedBytes, TypeAdapter, ValidationError

from karu import dates as karu_date
from karu._internal.errors import KaruError

__all__ = [
    "Address",
    "Attachment",
    "MailError",
    "Message",
    "coerce_address",
    "guard_custom_header",
    "guard_header",
]

_FORBIDDEN_HEADER_CHARS = ("\r", "\n", "\x00")
_HEADER_NAME_RE = re.compile(r"[!-9;-~]+")  # RFC 5322 field name: printable ASCII except ":"
_ADDRESS_SPECIALS_RE = re.compile(r'[\s()<>\[\]:;,\\"]')
_ENCODED_WORD_RE = re.compile(r"=(?=\?[^?]*\?[bq]\?)", re.IGNORECASE)
_BUILT_HEADERS = frozenset({"from", "to", "cc", "bcc", "reply-to", "subject", "mime-version"})
_LINK_HEADERS = ("archive", "help", "owner", "post", "subscribe", "unsubscribe")


class _LinkHeader(UnstructuredHeader, BaseHeader):
    """A ``List-*`` header, whose links mail apps read as they are (RFC 2369).

    Python writes an address that is too long for one line as encoded words, which only text has.
    """

    def fold(self, *, policy: Any) -> str:
        if not self.isascii():
            return super().fold(policy=policy)
        # Lines break between the links only. RFC 5322 allows 998 characters in one.
        first, *others = self.split() or [""]
        lines = [f"{self.name}: {first}"]
        for word in others:
            if len(lines[-1]) + 1 + len(word) > policy.max_line_length:
                lines.append("")
            lines[-1] += f" {word}"
        return policy.linesep.join(lines) + policy.linesep


def _message_policy() -> EmailPolicy[Any]:
    headers = HeaderRegistry()
    for name in _LINK_HEADERS:
        headers.map_to_type(f"list-{name}", _LinkHeader)
    return EmailPolicy(header_factory=headers)


_POLICY = _message_policy()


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


def _as_typed(text: str) -> str:
    """Return text that nobody decodes, for a header.

    ``=?utf-8?q?=E2=80=AE?=`` is how a header writes other characters (RFC 2047), so Python and mail
    apps would show those instead of what someone typed. An invisible space after the ``=`` stops
    it.
    """
    return _ENCODED_WORD_RE.sub("=\u200b", text)


def guard_custom_header(name: str, value: str) -> tuple[str, str]:
    """Validate a custom header; those built from the message's own fields are refused."""
    cleaned = guard_header(name, "header name").strip()
    if not _HEADER_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid mail header name: {name!r}.")
    if cleaned.lower() in _BUILT_HEADERS or cleaned.lower().startswith("content-"):
        raise ValueError(f"Mail header {cleaned!r} is set from the message itself.")
    return cleaned, guard_header(value, f"header value ({cleaned})")


@dataclass(frozen=True, slots=True)
class Address:
    """Validated email address with optional display name."""

    email: str
    name: str = ""

    def __post_init__(self) -> None:
        cleaned = guard_header(self.email, "address").strip()
        try:
            cleaned = ParsedAddress(addr_spec=cleaned).addr_spec  # without any comments
        except NonASCIILocalPartDefect as exc:  # valid for servers that support SMTPUTF8
            if _ADDRESS_SPECIALS_RE.search(cleaned):
                raise ValueError(f"Invalid email address: {self.email!r}.") from exc
        except (MessageError, ValueError, IndexError) as exc:
            raise ValueError(f"Invalid email address: {self.email!r}.") from exc
        object.__setattr__(self, "email", cleaned)
        raw_name = guard_header(self.name, "display name")
        object.__setattr__(self, "name", raw_name.strip())

    def format(self) -> str:
        return f'"{quote(_as_typed(self.name))}" <{self.email}>' if self.name else self.email


def coerce_address(value: Address | str, name: str = "") -> Address:
    """Convert a string or Address into a validated Address instance."""
    if isinstance(value, Address):
        return Address(email=value.email, name=name) if name else value
    parsed_name, parsed_email = parseaddr(guard_header(value, "address"))
    return Address(email=parsed_email or value, name=name or parsed_name)


@dataclass(frozen=True, slots=True)
class Attachment:
    """Validated email attachment (regular or inline CID)."""

    filename: str
    content: Annotated[bytes, EncodedBytes(encoder=Base64Encoder)]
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

    def mime_options(self) -> dict[str, Any]:
        """Keyword arguments for ``EmailMessage.add_attachment`` / ``add_related``."""
        maintype, subtype, params = _parse_content_type(self.content_type)
        return {
            "maintype": maintype,
            "subtype": subtype,
            "params": params,
            "filename": _as_typed(self.filename),
            "disposition": "inline" if self.inline else "attachment",
            "cid": _format_cid(self.content_id) if self.inline and self.content_id else None,
        }


_BINARY: tuple[str, str, dict[str, str]] = ("application", "octet-stream", {})


def _parse_content_type(content_type: str) -> tuple[str, str, dict[str, str]]:
    """Split a content type into main type, subtype and parameters (such as ``charset``)."""
    holder = EmailMessage()
    holder["Content-Type"] = content_type
    parsed = holder["Content-Type"]
    if parsed.defects:
        bare = content_type.partition(";")[0]  # keep a valid type whose parameters are malformed
        return _parse_content_type(bare) if bare != content_type else _BINARY
    return parsed.maintype, parsed.subtype, dict(parsed.params)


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
        for name in ("to", "cc", "bcc", "attachments"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        clean_headers = dict(guard_custom_header(k, v) for k, v in self.headers.items())
        object.__setattr__(self, "headers", clean_headers)

    def all_recipients(self) -> tuple[str, ...]:
        """Return all SMTP envelope recipient email addresses (to + cc + bcc)."""
        return tuple(addr.email for addr in (*self.to, *self.cc, *self.bcc))

    def to_email_message(self) -> EmailMessage:
        """Build a stdlib EmailMessage (multipart/alternative + related/attachments)."""
        msg = EmailMessage(policy=_POLICY)
        msg["From"] = self.from_address.format()
        if self.to:
            msg["To"] = ", ".join(a.format() for a in self.to)
        if self.cc:
            msg["Cc"] = ", ".join(a.format() for a in self.cc)
        if self.reply_to is not None:
            msg["Reply-To"] = self.reply_to.format()
        msg["Subject"] = _as_typed(self.subject)
        for name, value in self.headers.items():
            msg[name] = value
        if "Date" not in msg:
            msg["Date"] = karu_date.now()
        if "Message-ID" not in msg:
            domain = self.from_address.email.rpartition("@")[2]
            msg["Message-ID"] = make_msgid(domain=domain if domain.isascii() else "localhost")

        if self.text is not None and self.html is not None:
            msg.set_content(self.text)
            msg.add_alternative(self.html, subtype="html")
        elif self.html is not None:
            msg.set_content(self.html, subtype="html")
        else:
            msg.set_content(self.text if self.text is not None else "")
        html_part = msg.get_body(("html",))

        # Inline parts go first: a body that already has attachments can't become "related".
        for att in sorted(self.attachments, key=lambda a: not (a.inline and a.content_id)):
            if html_part is not None and att.inline and att.content_id:
                html_part.add_related(att.content, **att.mime_options())
            else:
                msg.add_attachment(att.content, **att.mime_options())
        return msg

    def to_json_dict(self) -> dict[str, Any]:
        """Serialize this message to a strict JSON-compatible dict (base64 attachments)."""
        return _message_adapter().dump_python(self, mode="json")

    @classmethod
    def from_json_dict(cls, data: Mapping[str, Any]) -> Message:
        """Reconstruct a validated Message from a JSON dict produced by to_json_dict()."""
        try:
            return _message_adapter().validate_python(dict(data))
        except ValidationError as exc:
            # Pydantic's own error quotes the text, which can have private links in it.
            problems = "; ".join(
                f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
                for error in exc.errors(include_input=False, include_url=False)
            )
            raise ValueError(f"This isn't a stored mail message: {problems}") from None


@cache
def _message_adapter() -> TypeAdapter[Message]:
    return TypeAdapter(Message)
