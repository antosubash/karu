"""Database seeders for the Karu starter application, listed in `app/bootstrap.py`.

`python main.py make:seeder <Name>` adds new ones to this tuple.
"""

from __future__ import annotations

from app.database.seeders.note_seeder import NoteSeeder
from karu.seed import Seeder

SEEDERS: tuple[Seeder, ...] = (NoteSeeder,)

__all__ = ["SEEDERS"]
