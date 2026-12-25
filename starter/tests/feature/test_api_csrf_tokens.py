"""Feature tests for CSRF tokens."""

from __future__ import annotations

from karu.testing import TestClient


async def test_issues_the_same_token_for_one_session(client: TestClient) -> None:
    first = (await client.get("/api/auth/csrf")).assert_ok().json()["csrf_token"]
    assert (await client.get("/api/auth/csrf")).json()["csrf_token"] == first
