"""Demo seed data (``db:seed``)."""

from __future__ import annotations

from karu.db import DB
from karu.seed import seeder
from renderfarm.factories import SceneFactory


async def _seed_scenes(db: DB) -> None:
    await SceneFactory().count(3).create(db=db)


SceneSeeder = seeder("scenes", _seed_scenes)
