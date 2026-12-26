"""The names of teams, which people type and other people read."""

from __future__ import annotations

__all__ = ["MAX_TEAM_NAME", "checked_team_name", "plain"]

MAX_TEAM_NAME = 100
_JOINERS = "\u200c\u200d"  # invisible, but some languages and emoji need them


def plain(name: str) -> str:
    """Return the name of a team without characters that hide or turn around the text."""
    return "".join(char for char in name if char.isprintable() or char in _JOINERS)


def checked_team_name(name: str) -> str:
    """Return the name to store, or raise if nothing to read is left of it or it is too long."""
    checked = " ".join(plain(" ".join(name.split())).split())
    # Only what joins letters is left of some names, and nobody sees that.
    can_be_read = any(char.isprintable() for char in checked)
    if not can_be_read or len(checked) > MAX_TEAM_NAME:
        raise ValueError(f"The name of a team has 1 to {MAX_TEAM_NAME} characters.")
    return checked
