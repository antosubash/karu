"""The `notes` database seeder."""

from __future__ import annotations

from app.database.factories import NoteFactory
from karu.db import DB
from karu.seed import seeder


async def _seed_notes(db: DB) -> None:
    await NoteFactory().count(3).create_many(db=db)


NoteSeeder = seeder("notes", _seed_notes)
