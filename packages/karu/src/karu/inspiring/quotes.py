"""Curated engineering quotes selected with secrets.choice."""

from __future__ import annotations

import secrets

__all__ = ["QUOTES", "quote", "quotes"]

QUOTES: tuple[str, ...] = (
    "Simplicity is the soul of efficiency. — Austin Freeman",
    "Make it work, make it right, make it fast. — Kent Beck",
    "Explicit is better than implicit. — Tim Peters",
    "Simple is better than complex. — Tim Peters",
    "Readability counts. — Tim Peters",
    "Errors should never pass silently. — Tim Peters",
    "Programs must be written for people to read. — Harold Abelson",
    "Simplicity is prerequisite for reliability. — Edsger W. Dijkstra",
    "Premature optimization is the root of all evil. — Donald Knuth",
    "Deleting code is the best kind of refactoring. — Unknown",
    "Good software is simple to change. — Dave Thomas",
    "Boring technology lets you spend innovation tokens wisely. — Dan McKinley",
    "Test behavior, not implementation details. — Kent Beck",
    "Clear interfaces outlive clever implementations. — Unknown",
    "Measure before optimizing. — Unknown",
    "Small commits make big problems tractable. — Unknown",
    "Correctness first, speed second. — Unknown",
    "The cheapest bug is the one prevented by design. — Unknown",
)


def quote() -> str:
    """Return a single randomly selected quote."""
    return secrets.choice(QUOTES)


def quotes() -> tuple[str, ...]:
    """Return the immutable tuple of all quotes."""
    return QUOTES
