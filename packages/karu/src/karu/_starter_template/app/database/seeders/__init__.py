"""Database seeders for {{app_name}}, listed in `app/bootstrap.py`.

`python main.py make:seeder <Name>` adds new ones to this tuple.
"""

from __future__ import annotations

from karu.seed import Seeder

SEEDERS: tuple[Seeder, ...] = ()

__all__ = ["SEEDERS"]
