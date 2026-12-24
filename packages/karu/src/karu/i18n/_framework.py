"""List the messages that Karu itself shows, for the ``karu`` translation domain."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from karu._internal.errors import HttpError
from karu.i18n._extract import Message, scan_calls
from karu.i18n._pydantic import pydantic_messages

__all__ = ["framework_messages"]

# Details of HTTP errors stay English on the exception, for logs, and are translated when shown.
_HTTP_DETAILS: Final = (
    "Internal Server Error",
    "This action is unauthorized.",
    "Authentication required.",
    "Current password is incorrect.",
    "Email address is not verified.",
    "This link is invalid or has expired.",
    "This link no longer works: its workflow has ended.",
)
_NAMES: Final = {"tr": 1, "trn": 2}


def _http_details(cls: type[HttpError] = HttpError) -> Iterator[str]:
    for child in cls.__subclasses__():
        if child.__module__.startswith("karu."):
            yield child.default_detail
            yield from _http_details(child)


def framework_messages() -> list[Message]:
    """Return every message in the ``karu`` domain, without duplicates, sorted by text."""
    found: dict[str, Message] = {}
    root = Path(__file__).resolve().parent.parent
    for path in sorted(root.rglob("*.py")):
        if "_starter_template" in path.parts:
            continue
        for _, name, strings in scan_calls(ast.parse(path.read_bytes()), _NAMES):
            if strings is not None:
                plural = strings[1] if name == "trn" else None
                found.setdefault(strings[0], Message(strings[0], plural=plural))
    for text in (*_HTTP_DETAILS, *_http_details()):
        found.setdefault(text, Message(text))
    for singular, plural in pydantic_messages():
        found.setdefault(singular, Message(singular, plural=plural))
    return sorted(found.values(), key=lambda m: m.msgid)
