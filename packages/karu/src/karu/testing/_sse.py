"""Server-Sent Events parsing for test responses."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from karu._internal.json import decode_json

__all__ = ["SSEParser", "ServerSentEvent", "split_lines"]

_LINE_END = re.compile(r"\r\n|\r|\n")


def split_lines(text: str) -> list[str]:
    """Split on CR, LF and CRLF only. ``str.splitlines()`` also splits on U+2028 and others,
    which JSON data may hold unescaped."""
    return _LINE_END.split(text)


@dataclass(frozen=True, slots=True)
class ServerSentEvent:
    """One parsed SSE frame (``event`` defaults to ``"message"`` per the SSE spec)."""

    data: str = ""
    event: str = "message"
    id: str | None = None
    retry: int | None = None

    def json(self) -> Any:
        return decode_json(self.data)


class SSEParser:
    """Feed it one line at a time; a blank line completes an event."""

    def __init__(self) -> None:
        self._data: list[str] = []
        self._fields: dict[str, str] = {}

    def feed(self, line: str) -> ServerSentEvent | None:
        if line == "":
            data, fields = self._data, self._fields
            self._data, self._fields = [], {}
            if not data and not fields:
                return None
            retry = fields.get("retry", "")
            return ServerSentEvent(
                data="\n".join(data),
                event=fields.get("event") or "message",
                id=fields.get("id"),
                retry=int(retry) if retry.isdigit() else None,
            )
        if line.startswith(":"):
            return None
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "data":
            self._data.append(value)
        elif name in ("event", "id", "retry"):
            self._fields[name] = value
        return None
