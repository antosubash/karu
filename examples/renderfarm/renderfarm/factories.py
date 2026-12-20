"""Model factories (tests + seeders)."""

from __future__ import annotations

from typing import Any

from karu.factory import Factory
from renderfarm.models import Scene


class SceneFactory(Factory[Scene]):
    model = Scene

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.sentence(nb_words=3).rstrip("."),
            "path": f"scenes/{fake.uuid4()}.scene",
            "size": 64,
            "frames": 6,
        }
