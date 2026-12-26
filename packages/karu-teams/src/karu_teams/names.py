"""The names of teams, which people type and other people read."""

from __future__ import annotations

import unicodedata

__all__ = ["MAX_TEAM_NAME", "checked_team_name", "plain"]

MAX_TEAM_NAME = 100
_TURNS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_UNSEEN = frozenset({"Cc", "Cf", "Cs", "Mn", "Me", "Zs", "Zl", "Zp"})
_BLANKS = frozenset("\u115f\u1160\u2800\u3164\uffa0")
"""Letters and symbols that look like nothing."""
_JOINERS = "\u200c\u200d"  # invisible, but some languages and emoji need them


def plain(name: str) -> str:
    """Return the name of a team without characters that hide or turn around the text."""
    return "".join(char for char in name if char.isprintable() or char in _JOINERS)


def checked_team_name(name: str) -> str:
    """Return the name to store, or raise if nobody could read it or it is too long.

    It keeps what is only invisible in some places, such as in the flag of Wales, and characters
    that are too new for this version of Python.
    """
    checked = " ".join("".join(char for char in name if not _is_harmful(char)).split())
    if not any(_can_be_seen(char) for char in checked) or len(checked) > MAX_TEAM_NAME:
        raise ValueError(f"The name of a team has 1 to {MAX_TEAM_NAME} characters.")
    return checked


def _is_harmful(char: str) -> bool:
    """Return whether a character breaks the text around it, or turns it around."""
    return char in _TURNS or (unicodedata.category(char) in ("Cc", "Cs") and not char.isspace())


def _can_be_seen(char: str) -> bool:
    return char not in _BLANKS and unicodedata.category(char) not in _UNSEEN
