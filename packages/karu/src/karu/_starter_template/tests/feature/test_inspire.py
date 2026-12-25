"""Tests for the inspire command."""

from __future__ import annotations

from karu.testing import TestClient


async def test_inspire_command_prints_a_quote(client: TestClient) -> None:
    result = await client.command().run("inspire")
    assert result.exit_code == 0
    assert result.output.strip()
