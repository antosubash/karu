"""E.164 phone number normalization and validation helpers."""

from __future__ import annotations

import re

__all__ = ["normalize"]

_STRIP_CHARS_RE = re.compile(r"[\s\-().]+")
_E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}$")
_COUNTRY_CODE_RE = re.compile(r"^[1-9][0-9]{0,2}$")


def normalize(phone: str, *, default_country_code: str | None = None) -> str:
    """Normalize a formatted phone number into strict E.164 format (``+[1-9]\\d{6,14}``).

    Strips spaces, dashes, dots, and parentheses, converts a leading ``00``
    international prefix to ``+``, and optionally prepends ``default_country_code``
    (e.g. ``"1"`` or ``"+43"``) when no international prefix is present.
    Raises ``ValueError`` if the result is not a valid E.164 number.
    """
    if not isinstance(phone, str):
        raise ValueError("Phone number must be a string.")
    cleaned = _STRIP_CHARS_RE.sub("", phone.strip())
    if not cleaned:
        raise ValueError("Phone number must be non-empty.")

    if cleaned.startswith("+"):
        candidate = cleaned
    elif cleaned.startswith("00"):
        candidate = f"+{cleaned[2:]}"
    elif default_country_code is not None:
        cc = _STRIP_CHARS_RE.sub("", default_country_code.strip()).removeprefix("+")
        if not _COUNTRY_CODE_RE.fullmatch(cc):
            raise ValueError(f"Invalid default_country_code: {default_country_code!r}.")
        national = cleaned[1:] if cleaned.startswith("0") else cleaned
        candidate = f"+{cc}{national}"
    else:
        raise ValueError(f"Invalid E.164 phone number (missing '+' prefix): {phone!r}.")

    if not _E164_RE.fullmatch(candidate):
        raise ValueError(f"Invalid E.164 phone number: {phone!r}.")
    return candidate
