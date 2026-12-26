"""How many values a JSON body has, counted on its bytes before anything is built from them."""

from __future__ import annotations

import re

from karu._internal.errors import PayloadTooLargeError

__all__ = ["check_json_values"]

# The closing quote is optional, so that a search never starts again inside a text without one.
_STRING_RE = re.compile(rb'"(?:[^"\\]++|\\.)*+"?', re.DOTALL)


def _separators(raw: bytes, start: int, end: int) -> int:
    return raw.count(b",", start, end) + raw.count(b"[", start, end) + raw.count(b"{", start, end)


def check_json_values(raw: bytes, max_values: int) -> None:
    """Answer ``413`` for a body with more than ``max_values`` values.

    Each value but the first follows a ``,``, ``[`` or ``{``, so one more than those outside
    strings is the count. An empty list or object adds one of its own.
    """
    if _separators(raw, 0, len(raw)) < max_values:  # also with those inside strings
        return
    count, end = 1, 0
    for number, string in enumerate(_STRING_RE.finditer(raw)):
        count += _separators(raw, end, string.start())
        end = string.end()
        # A value has at most one key, so more strings than this are more values as well.
        if count > max_values or number >= 2 * max_values:
            break
    else:
        count += _separators(raw, end, len(raw))
        if count <= max_values:
            return
    raise PayloadTooLargeError(
        "Request body has more than {count} values.", values={"count": max_values}
    )
