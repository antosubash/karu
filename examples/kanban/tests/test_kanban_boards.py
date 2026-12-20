"""Boards: Inertia pages, eager loading, pagination, policies, head + JSON-LD, soft deletes."""

from __future__ import annotations

from pathlib import Path

from kanban.models import Card
from kanban.testing import (
    HTML,
    api,
    columns_of,
    csrf_headers,
    kanban_client,
    login,
    make_board,
    make_user,
)
from karu import model


async def test_create_board_via_inertia_form_seeds_columns_and_owner(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        await login(client, ada.email)
        res = await client.post(
            "/boards",
            data={"name": "Q3 Launch", "description": "Everything"},
            headers={**HTML, **csrf_headers(client)},
        )
        res.assert_status(303)
        page = await client.get(res.headers["location"], headers=HTML)
        inertia = page.assert_ok().assert_inertia("Boards/Show")
        inertia.where("board.name", "Q3 Launch").count("columns", 3).count("members", 1)
        inertia.where("members.0.role", "owner")
        page.assert_see("application/ld+json").assert_see("BreadcrumbList")
        page.assert_see("<title>Q3 Launch · Kanban Live</title>")
        page.assert_see("/build/assets/app-3f9a1c.js")  # Vite manifest fixture resolved


async def test_board_validation_errors_use_sometimes_and_redirect_back(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        await login(client, ada.email)
        bad = await client.post(
            "/boards", data={"name": ""}, headers={**HTML, **csrf_headers(client)}
        )
        bad.assert_status(303).assert_validation_errors(["name"])


async def test_index_paginates_and_eager_loads_counts(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        for i in range(11):
            await make_board(client, ada, name=f"Board {i:02d}")
        other = await make_user(client, "Eve")
        await make_board(client, other, name="Not mine")
        await login(client, ada.email)

        first = await client.get("/boards", headers=HTML)
        first.assert_ok().assert_inertia("Boards/Index").count("boards", 9)
        first.assert_inertia().where("pagination.total", 11).where("pagination.last_page", 2)
        first.assert_inertia().where("boards.0.name", "Board 10").where("boards.0.owner", "Ada")
        second = await client.get("/boards?page=2", headers=HTML)
        second.assert_inertia().count("boards", 2)


async def test_policies_hide_boards_from_non_members_and_limit_owner_actions(
    tmp_path: Path,
) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        owner = await make_user(client, "Owner")
        member = await make_user(client, "Member")
        outsider = await make_user(client, "Outsider")
        board = await make_board(client, owner, member)

        await login(client, outsider.email)
        (await client.get(f"/boards/{board.id}", headers=HTML)).assert_not_found()
        (await client.get(api(board, "/cards"))).assert_not_found()

        client.clear_cookies()
        await login(client, member.email)
        (await client.get(f"/boards/{board.id}", headers=HTML)).assert_ok()
        denied = await client.delete(
            f"/boards/{board.id}", headers={**HTML, **csrf_headers(client)}
        )
        denied.assert_forbidden()

        client.clear_cookies()
        await login(client, owner.email)
        gone = await client.delete(f"/boards/{board.id}", headers={**HTML, **csrf_headers(client)})
        gone.assert_status(303)
        (await client.get(f"/boards/{board.id}", headers=HTML)).assert_not_found()


async def test_archived_cards_are_soft_deleted_and_paginated(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        board = await make_board(client, ada)
        db = client.app.db
        todo = (await columns_of(client, board))[0]
        for i in range(12):
            card = await model.create(
                Card, {"board_id": board.id, "column_id": todo.id, "title": f"c{i}"}, db=db
            )
            if i < 11:
                await model.delete(card, db=db)
        await login(client, ada.email)

        visible = await client.get(api(board, "/cards"))
        assert [c["title"] for c in visible.json()["cards"]] == ["c11"]
        arch = await client.get(f"/boards/{board.id}/archived", headers=HTML)
        arch.assert_inertia("Boards/Archived").count("cards", 10).where("pagination.total", 11)
        arch.assert_see("noindex")
