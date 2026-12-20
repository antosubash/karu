"""Boot, routing, migrations and welcome page."""

from __future__ import annotations

from pathlib import Path

from kanban.testing import HTML, kanban_client


async def test_boot_health_and_route_list(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client:
        (await client.get("/up")).assert_ok()
        listing = await client.command().run("route:list")
        assert listing.exit_code == 0
        for name in ("boards.show", "api.cards.move", "ws.board", "invites.accept"):
            assert name in listing.output
        assert client.get_route("boards.show", 7) == "http://localhost/boards/7"


async def test_welcome_has_head_and_json_ld(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client:
        res = await client.get("/", headers=HTML)
        res.assert_ok().assert_see("Kanban Live")
        res.assert_see("application/ld+json").assert_see("WebSite")
        res.assert_see("<title>Collaborative boards · Kanban Live</title>")
