"""Factory producing Note rows for tests and seeders."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.models import Note
from karu.factory import Factory

if TYPE_CHECKING:
    from faker import Faker


class NoteFactory(Factory[Note]):
    """Factory producing Note records for tests and seeders."""

    model = Note

    def definition(self, fake: Faker) -> dict[str, Any]:
        return {
            "title": fake.sentence(nb_words=4).rstrip("."),
            "body": fake.paragraph(),
        }
