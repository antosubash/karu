"""String manipulation and cryptographically secure identifier utilities."""

from karu.strings.case import (
    camel,
    is_match,
    kebab,
    limit,
    mask,
    resembles,
    slug,
    snake,
    squish,
    studly,
)
from karu.strings.ids import password, random, ulid, uuid4, uuid7
from karu.strings.inflect import plural, singular

__all__ = [
    "camel",
    "is_match",
    "kebab",
    "limit",
    "mask",
    "password",
    "plural",
    "random",
    "resembles",
    "singular",
    "slug",
    "snake",
    "squish",
    "studly",
    "ulid",
    "uuid4",
    "uuid7",
]
