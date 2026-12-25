"""Checks that the app keeps to the standards in .agents/skills/building-modules/SKILL.md."""

from __future__ import annotations

from karu.testing import TestClient
from karu.testing.contracts import contract_app_structure


async def test_the_app_follows_its_standards(client: TestClient) -> None:
    contract_app_structure(client.app, exempt=())
