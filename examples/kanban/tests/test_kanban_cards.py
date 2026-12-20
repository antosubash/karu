"""Card JSON API: optimistic concurrency, soft deletes, morph comments/activity, validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kanban.models import Activity, Card, Comment
from kanban.testing import (
    api,
    columns_of,
    json_headers,
    kanban_client,
    login,
    make_board,
    make_user,
)
from karu import model
from karu.testing import TestClient


async def _setup(client: TestClient) -> tuple[Any, Any, Any, list[Any]]:
    ada = await make_user(client)
    bob = await make_user(client, "Bob")
    board = await make_board(client, ada, bob)
    await login(client, ada.email)
    return ada, bob, board, await columns_of(client, board)


async def _card(client: TestClient, board: Any, title: str, column_id: int) -> dict[str, Any]:
    res = await client.post(
        api(board, "/cards"),
        json={"title": title, "column_id": column_id},
        headers=json_headers(client),
    )
    res.assert_created()
    return dict(res.json())


async def test_create_card_validates_and_positions(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        _, _, board, (todo, _doing, _done) = await _setup(client)
        h = json_headers(client)
        (await client.post(api(board, "/cards"), json={"title": ""}, headers=h)).assert_status(422)
        bad_col = await client.post(
            api(board, "/cards"), json={"title": "x", "column_id": 9999}, headers=h
        )
        bad_col.assert_status(422)
        a = await _card(client, board, "A", todo.id)
        b = await _card(client, board, "B", todo.id)
        assert (a["position"], b["position"], a["version"]) == (0, 1, 1)


async def test_move_uses_optimistic_concurrency_and_409_returns_current(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        _, _, board, (todo, doing, _done) = await _setup(client)
        h = json_headers(client)
        card = await _card(client, board, "A", todo.id)
        move = api(board, f"/cards/{card['id']}/move")
        ok = await client.post(
            move, json={"column_id": doing.id, "position": 0, "version": 1}, headers=h
        )
        ok.assert_ok()
        assert ok.json()["version"] == 2 and ok.json()["column_id"] == doing.id

        stale = await client.post(
            move, json={"column_id": todo.id, "position": 0, "version": 1}, headers=h
        )
        stale.assert_status(409)
        body = stale.json()
        assert body["error"] == "conflict"
        assert body["current"]["column_id"] == doing.id and body["current"]["version"] == 2

        url = api(board, f"/cards/{card['id']}")
        (await client.patch(url, json={"title": "Zed", "version": 1}, headers=h)).assert_status(409)
        patched = await client.patch(url, json={"title": "Zed", "version": 2}, headers=h)
        patched.assert_ok()
        assert patched.json()["title"] == "Zed" and patched.json()["version"] == 3


async def test_move_shifts_siblings_and_rejects_foreign_columns(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada, _, board, (todo, _doing, _done) = await _setup(client)
        h = json_headers(client)
        cards = [await _card(client, board, t, todo.id) for t in "ABC"]
        await client.post(
            api(board, f"/cards/{cards[2]['id']}/move"),
            json={"column_id": todo.id, "position": 0, "version": 1},
            headers=h,
        )
        listing = (await client.get(api(board, "/cards"))).json()["cards"]
        assert [c["title"] for c in listing] == ["C", "A", "B"]

        other = await make_board(client, ada, name="Other")
        foreign = (await columns_of(client, other))[0]
        bad = await client.post(
            api(board, f"/cards/{cards[0]['id']}/move"),
            json={"column_id": foreign.id, "position": 0, "version": 1},
            headers=h,
        )
        bad.assert_status(422)


async def test_archive_restore_soft_delete_and_activity_log(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        _, _, board, (todo, *_rest) = await _setup(client)
        h = json_headers(client)
        card = await _card(client, board, "A", todo.id)
        url = api(board, f"/cards/{card['id']}")
        (await client.delete(url, headers=h)).assert_ok()
        assert (await client.get(api(board, "/cards"))).json()["cards"] == []
        db = client.app.db
        assert await model.query(Card, db=db).count() == 0
        assert await model.query(Card, db=db).only_trashed().count() == 1
        patch = await client.patch(url, json={"title": "x", "version": 1}, headers=h)
        patch.assert_not_found()

        restored = await client.post(url + "/restore", headers=h)
        restored.assert_ok()
        assert restored.json()["archived"] is False
        acts = [a.action for a in await model.query(Activity, db=db).order_by("id").get()]
        assert acts == ["card.created", "card.archived", "card.restored"]
        feed = (await client.get(api(board, "/activity"))).json()
        assert feed["items"][0]["action"] == "card.restored"


async def test_comments_are_polymorphic_on_cards_and_boards(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        _, _, board, (todo, *_rest) = await _setup(client)
        h = json_headers(client)
        card = await _card(client, board, "A", todo.id)
        c1 = await client.post(
            api(board, f"/cards/{card['id']}/comments"), json={"body": "on card"}, headers=h
        )
        c2 = await client.post(api(board, "/comments"), json={"body": "on board"}, headers=h)
        c1.assert_created()
        c2.assert_created()
        assert c1.json()["on"] == "card" and c2.json()["on"] == "board"
        assert c1.json()["author"]["name"] == "Ada"
        (await client.post(api(board, "/comments"), json={"body": ""}, headers=h)).assert_status(
            422
        )

        listed = (await client.get(api(board, f"/cards/{card['id']}/comments"))).json()
        assert [c["body"] for c in listed["comments"]] == ["on card"]
        async with client.scope():  # morph map is resolved from the active App scope
            rows = await model.query(Comment).order_by("id").with_("commentable").get()
        assert [type(r.commentable).__name__ for r in rows] == ["Card", "Board"]
