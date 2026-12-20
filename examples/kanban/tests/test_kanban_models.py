"""Models, relations (incl. morph), factories, seeders, events fake and console commands."""

from __future__ import annotations

from pathlib import Path

from kanban.events import CardCreated
from kanban.factories import BoardFactory, CardFactory, UserFactory
from kanban.models import Activity, Board, Card, Column, Comment
from kanban.seeders import DEMO_PASSWORD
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
from karu._internal.json import encode_json_str


async def test_factories_and_relations(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        db = client.app.db
        made = UserFactory().make(name="Unsaved")
        assert made.id is None and made.name == "Unsaved"
        owner = await UserFactory().unique("email").create(db=db)
        member = await UserFactory().create(db=db)
        board = await BoardFactory().create(db=db, owner_id=owner.id)
        await model.attach(board, owner, pivot={"role": "owner"}, relation="members", db=db)
        await model.attach(board, member, pivot={"role": "member"}, relation="members", db=db)
        col = await model.create(Column, {"board_id": board.id, "name": "c"}, db=db)
        cards = await CardFactory().count(3).create(db=db, board_id=board.id, column_id=col.id)
        assert len(cards) == 3

        async with client.scope():
            loaded = await (
                model.query(Board)
                .with_("owner", "members", "cards", "columns.cards")
                .with_count("cards")
                .find_or_fail(board.id)
            )
            assert loaded.owner.id == owner.id
            assert {model.pivot(m)["role"] for m in loaded.members} == {"owner", "member"}
            assert len(loaded.cards) == 3 and model.aggregate(loaded, "cards_count") == 3
            assert len(loaded.columns[0].cards) == 3

            # many-to-many from the other side + sync
            boards = await model.related(member, Board, relation="boards").get()
            assert [b.id for b in boards] == [board.id]
            res = await model.sync(board, [owner], relation="members")
            assert res["detached"] == [member.id]

            # morph: activity subject points at a card; card.activities is the inverse
            await model.create(
                Activity,
                {
                    "board_id": board.id,
                    "action": "x",
                    "subject_type": "card",
                    "subject_id": cards[0].id,
                    "meta": {"k": 1},
                },
            )
            card = (
                await model.query(Card)
                .with_("activities", "board", "column")
                .find_or_fail(cards[0].id)
            )
            assert card.activities[0].meta == {"k": 1}
            assert card.board.id == board.id and card.column.id == col.id
            act = await model.query(Activity).with_("subject").first_or_fail()
            assert isinstance(act.subject, Card)
            await model.create_related(
                board, Comment, {"user_id": owner.id, "body": "hi"}, relation="comments"
            )
            assert await model.related(board, Comment, relation="comments").count() == 1


async def test_seeder_and_console_commands(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client:
        mig = await client.command().run("migrate")
        assert mig.exit_code == 0 and "create_columns_cards" in mig.output
        status = await client.command().run("migrate:status")
        assert status.exit_code == 0
        seed = await client.command().run("db:seed")
        assert seed.exit_code == 0, seed.output
        db = client.app.db
        assert await db.table("users").count() == 2
        assert await db.table("cards").count() == 6
        assert await db.table("comments").count() == 1
        await login(client, "alice@example.com", DEMO_PASSWORD)
        shown = await client.get("/boards", headers={"Accept": "text/html"})
        shown.assert_inertia("Boards/Index").where("boards.0.name", "Launch plan")
        events = await client.command().run("event:list")
        assert "BoardEvent" in events.output


async def test_card_create_dispatches_event(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        board = await make_board(client, ada)
        todo = (await columns_of(client, board))[0]
        await login(client, ada.email)
        with client.fake_events(except_=(Activity,)) as fake:
            res = await client.post(
                api(board, "/cards"),
                json={"title": "t", "column_id": todo.id},
                headers=json_headers(client),
            )
            res.assert_created()
            fake.assert_dispatched(CardCreated)


async def test_user_model_hides_password(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        user = await make_user(client)
        assert "password" not in encode_json_str(user)
