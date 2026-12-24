"""Factory producing Note rows for tests and seeders."""

from __future__ import annotations

from typing import Any

from app.models import Note
from karu.factory import Factory


class NoteFactory(Factory[Note]):
    """Factory producing Note records for tests and seeders."""

    model = Note

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "title": fake.sentence(nb_words=4).rstrip("."),
            "body": fake.paragraph(),
        }
