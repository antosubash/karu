"""Local Faker instantiation with deterministic stdlib fallback."""

from __future__ import annotations

import random
import secrets
import uuid
from typing import Any

__all__ = ["make_fake"]


class _FallbackFaker:
    """Minimal deterministic stdlib fallback used when faker is not installed."""

    _WORDS = ("amber", "birch", "cedar", "delta", "ember", "frost", "grove", "harbor", "ivy")
    _FIRST = ("Alice", "Ben", "Clara", "David", "Elena", "Felix", "Grace", "Hugo", "Iris")
    _LAST = ("Adams", "Baker", "Clark", "Diaz", "Evans", "Fisher", "Grant", "Hayes", "Jones")

    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed)  # noqa: S311

    def first_name(self) -> str:
        return self._rng.choice(self._FIRST)

    def last_name(self) -> str:
        return self._rng.choice(self._LAST)

    def name(self) -> str:
        return f"{self.first_name()} {self.last_name()}"

    def word(self) -> str:
        return self._rng.choice(self._WORDS)

    def sentence(self, nb_words: int = 5) -> str:
        return " ".join(self.word() for _ in range(max(1, nb_words))).capitalize() + "."

    def paragraph(self, nb_sentences: int = 2) -> str:
        return " ".join(self.sentence() for _ in range(max(1, nb_sentences)))

    def text(self, max_nb_chars: int = 80) -> str:
        return self.paragraph()[:max_nb_chars]

    def user_name(self) -> str:
        return f"{self.first_name().lower()}_{self._rng.randint(1, 9999)}"

    def email(self) -> str:
        return f"{self.user_name()}@example.com"

    def slug(self) -> str:
        return f"{self.word()}-{self.word()}-{self._rng.randint(10, 999)}"

    def uuid4(self) -> str:
        return str(uuid.UUID(int=self._rng.getrandbits(128), version=4))

    def random_int(self, min: int = 0, max: int = 9999) -> int:
        return self._rng.randint(min, max)

    def boolean(self) -> bool:
        return self._rng.choice((True, False))

    def url(self) -> str:
        return f"https://example.com/{self.slug()}"


def make_fake(seed: int | None) -> Any:
    """Return a per-factory Faker instance (never touches global Faker.seed())."""
    try:
        from faker import Faker  # type: ignore[import-not-found]
    except ImportError:
        return _FallbackFaker(seed)
    instance = Faker()
    instance.seed_instance(seed if seed is not None else secrets.randbits(64))
    return instance
