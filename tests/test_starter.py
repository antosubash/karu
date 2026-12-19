"""Tests for the incremental Phase 1 & Phase 2a starter application."""

from __future__ import annotations

from pathlib import Path

from app.bootstrap import create_options
from karu.config import read_testing_env
from karu.testing import TestClient


async def test_starter_routes_and_cli(tmp_path: Path) -> None:
    db_file = tmp_path / "starter.db"
    opts = create_options(
        env=read_testing_env(
            {"APP_NAME": "Karu Starter", "DB_URL": f"sqlite+aiosqlite:///{db_file}"}
        )
    )
    async with TestClient(opts) as client:
        (await client.get("/")).assert_ok().assert_see_text("Karu Starter").assert_see_text(
            "testing"
        )
        (await client.get("/api/ping")).assert_ok().assert_json(
            {"status": "ok", "framework": "karu"}
        )
        (await client.get("/up")).assert_ok().assert_see("ok")

        assert client.get_route("home") == "http://localhost/"
        assert client.get_route("api.ping") == "http://localhost/api/ping"

        route_list = await client.command().run("route:list")
        assert route_list.exit_code == 0
        assert "home" in route_list.output
        assert "api.ping" in route_list.output
        assert "/up" in route_list.output

        mig_res = await client.command().run("migrate")
        assert mig_res.exit_code == 0
        assert "m20260101000000_create_notes" in mig_res.output

        created = await client.post("/api/notes", json={"title": "Hello", "body": "World"})
        created.assert_status(201)
        listed = await client.get("/api/notes")
        listed.assert_ok()
        data = listed.json()
        assert len(data["notes"]) == 1
        assert data["notes"][0]["title"] == "Hello"
        assert data["notes"][0]["body"] == "World"
