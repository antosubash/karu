"""Demo data: two users, a shared board with cards, comments and activity."""

from __future__ import annotations

from kanban.factories import CardFactory
from kanban.models import Activity, Board, Card, Column, Comment, User
from karu import model, require_app
from karu.db import DB
from karu.seed import seeder

DEMO_PASSWORD = "password"  # noqa: S105 - documented demo credential


async def _seed_demo(db: DB) -> None:
    pw = await require_app("kanban").hasher.make(DEMO_PASSWORD)
    alice = await model.create(
        User, {"name": "Alice", "email": "alice@example.com", "password": pw}, db=db
    )
    bob = await model.create(
        User, {"name": "Bob", "email": "bob@example.com", "password": pw}, db=db
    )
    board = await model.create(
        Board,
        {
            "owner_id": alice.id,
            "name": "Launch plan",
            "slug": "launch-plan",
            "description": "Ship it.",
        },
        db=db,
    )
    await model.attach(board, alice, pivot={"role": "owner"}, relation="members", db=db)
    await model.attach(board, bob, pivot={"role": "member"}, relation="members", db=db)
    columns = [
        await model.create(Column, {"board_id": board.id, "name": n, "position": i}, db=db)
        for i, n in enumerate(("To do", "Doing", "Done"))
    ]
    for column in columns:
        for pos, card in enumerate(
            await CardFactory().count(2).create(db=db, board_id=board.id, column_id=column.id)
        ):
            await db.table("cards").where("id", card.id).update({"position": pos})
    first = await model.query(Card, db=db).order_by("id").first_or_fail()
    await model.create_related(
        first, Comment, {"user_id": bob.id, "body": "Looks good!"}, relation="comments", db=db
    )
    await model.create(
        Activity,
        {
            "board_id": board.id,
            "user_id": alice.id,
            "action": "board.created",
            "subject_type": "board",
            "subject_id": board.id,
        },
        db=db,
    )


DemoSeeder = seeder("demo", _seed_demo)
SEEDERS = (DemoSeeder,)
