"""Tests for karu.pagination, karu.factory, karu.seed, DbSeedCommand, and App boot checks."""

from __future__ import annotations

import base64
import sys
import types
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

import pytest

from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu.app import App
from karu.config.env import Env
from karu.config.models import AppConfig, Config, DatabaseConfig
from karu.console.builtin import default_commands, standalone_commands
from karu.db import DB, QueryEvent, open_db
from karu.factory import Factory
from karu.options import Options
from karu.pagination import (
    Cursor,
    CursorPaginator,
    Paginator,
    ScrollMetadata,
    SimplePaginator,
    cursor_paginate_query,
    paginate_query,
    simple_paginate_query,
)
from karu.seed import SeedRunner, seeder
from karu.testing import TestClient


async def _make_notes_db() -> DB:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await db.exec(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE
        )
        """
    )
    await db.exec(
        """
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            title TEXT NOT NULL,
            published INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    return db


async def _seed_notes(db: DB, count: int) -> None:
    await db.table("users").insert({"name": "Owner", "email": "owner@example.com"})
    rows = [{"user_id": 1, "title": f"Note {i}", "published": i % 2} for i in range(1, count + 1)]
    await db.table("notes").insert_many(rows)


async def test_paginator_metadata_map_and_to_dict() -> None:
    db = await _make_notes_db()
    try:
        await _seed_notes(db, 12)
        p1 = await paginate_query(db.table("notes").order_by("id", "asc"), page=1, per_page=5)
        assert isinstance(p1, Paginator)
        assert p1.total == 12
        assert p1.per_page == 5
        assert p1.current_page == 1
        assert p1.last_page == 3
        assert p1.from_ == 1
        assert p1.to == 5
        assert p1.has_more_pages is True
        assert p1.has_previous_page is False
        assert p1.next_page == 2
        assert p1.previous_page is None
        assert [r["title"] for r in p1.items] == [f"Note {i}" for i in range(1, 6)]

        mapped = p1.map(lambda r: r["title"])
        assert mapped.items == [f"Note {i}" for i in range(1, 6)]
        as_dict = mapped.to_dict()
        assert as_dict["from"] == 1
        assert as_dict["to"] == 5
        assert as_dict["last_page"] == 3
        assert as_dict["next_page"] == 2
        assert as_dict["previous_page"] is None
        assert as_dict["has_more_pages"] is True

        p3 = await paginate_query(
            db.table("notes").order_by("id", "asc"),
            page=3,
            per_page=5,
            mapper=lambda r: r["title"],
        )
        assert p3.items == ["Note 11", "Note 12"]
        assert p3.from_ == 11
        assert p3.to == 12
        assert p3.has_more_pages is False
        assert p3.has_previous_page is True
        assert p3.next_page is None
        assert p3.previous_page == 2

        empty = await paginate_query(db.table("notes").order_by("id", "asc"), page=5, per_page=5)
        assert empty.items == []
        assert empty.from_ is None
        assert empty.to is None

        with pytest.raises(ValueError, match="page"):
            await paginate_query(db.table("notes"), page=0, per_page=5)
        with pytest.raises(ValueError, match="per_page"):
            await paginate_query(db.table("notes"), page=1, per_page=0)
    finally:
        await db.close()


async def test_simple_paginator_skips_count_query() -> None:
    db = await _make_notes_db()
    seen_sql: list[str] = []
    db.on_query(lambda ev: seen_sql.append(ev.sql) if isinstance(ev, QueryEvent) else None)
    try:
        await _seed_notes(db, 7)
        seen_sql.clear()
        p1 = await simple_paginate_query(
            db.table("notes").order_by("id", "asc"), page=1, per_page=3
        )
        assert isinstance(p1, SimplePaginator)
        assert len(p1.items) == 3
        assert p1.has_more is True
        assert p1.next_page == 2
        assert p1.previous_page is None
        assert p1.from_ == 1
        assert p1.to == 3
        assert all("COUNT(" not in sql.upper() for sql in seen_sql)

        p3 = await simple_paginate_query(
            db.table("notes").order_by("id", "asc"), page=3, per_page=3
        )
        assert [r["id"] for r in p3.items] == [7]
        assert p3.has_more is False
        assert p3.next_page is None
        assert p3.previous_page == 2
        mapped = p3.map(lambda r: r["title"])
        assert mapped.to_dict()["items"] == ["Note 7"]
        assert mapped.to_dict()["has_more_pages"] is False
    finally:
        await db.close()


def test_cursor_encode_decode_and_reject_tampered() -> None:
    cur = Cursor(values=(42, "abc"), points_to_next=True)
    encoded = cur.encode()
    assert "=" not in encoded
    decoded = Cursor.decode(encoded)
    assert decoded == cur

    # Padded form also decodes cleanly.
    padded = encoded + "=" * (-len(encoded) % 4)
    assert Cursor.decode(padded) == cur

    bad_payloads = [
        "",
        "!!!not-base64!!!",
        "a",
        base64.urlsafe_b64encode(b"not-json").decode("ascii"),
        base64.urlsafe_b64encode(b'{"v": [], "n": true}').decode("ascii"),
        base64.urlsafe_b64encode(b'{"v": [1], "n": "yes"}').decode("ascii"),
        base64.urlsafe_b64encode(b'{"v": [1], "n": true, "extra": 1}').decode("ascii"),
        base64.urlsafe_b64encode(b"[1, 2]").decode("ascii"),
    ]
    for raw in bad_payloads:
        with pytest.raises(ValueError):
            Cursor.decode(raw)


async def test_cursor_paginate_forward_backward_and_desc() -> None:
    db = await _make_notes_db()
    try:
        # Empty table
        empty = await cursor_paginate_query(db.table("notes"), per_page=3)
        assert isinstance(empty, CursorPaginator)
        assert empty.items == []
        assert empty.next_cursor is None
        assert empty.prev_cursor is None
        assert empty.has_more is False

        await _seed_notes(db, 7)

        # Forward asc
        p1 = await cursor_paginate_query(
            db.table("notes").order_by("id", "asc"),
            order_column="id",
            direction="asc",
            per_page=3,
        )
        assert [r["id"] for r in p1.items] == [1, 2, 3]
        assert p1.prev_cursor is None
        assert p1.next_cursor is not None
        assert p1.has_more is True

        p2 = await cursor_paginate_query(
            db.table("notes").order_by("id", "asc"),
            order_column="id",
            direction="asc",
            cursor=p1.next_cursor,
            per_page=3,
        )
        assert [r["id"] for r in p2.items] == [4, 5, 6]
        assert p2.prev_cursor is not None
        assert p2.next_cursor is not None
        assert p2.has_more is True

        meta = p2.scroll_metadata("cursor", current_cursor=p1.next_cursor)
        assert meta == ScrollMetadata(
            page_name="cursor",
            previous_page=p2.prev_cursor,
            next_page=p2.next_cursor,
            current_page=p1.next_cursor,
        )

        p3 = await cursor_paginate_query(
            db.table("notes"),
            order_column="id",
            direction="asc",
            cursor=p2.next_cursor,
            per_page=3,
        )
        assert [r["id"] for r in p3.items] == [7]
        assert p3.next_cursor is None
        assert p3.prev_cursor is not None
        assert p3.has_more is False

        # Backward traversal back to page 2 and page 1 (with pre-ordered query!)
        back_to_2 = await cursor_paginate_query(
            db.table("notes").order_by("id", "asc"),
            order_column="id",
            direction="asc",
            cursor=p3.prev_cursor,
            per_page=3,
        )
        assert [r["id"] for r in back_to_2.items] == [4, 5, 6]
        assert back_to_2.prev_cursor is not None
        assert back_to_2.next_cursor is not None

        back_to_1 = await cursor_paginate_query(
            db.table("notes").order_by("id", "asc"),
            order_column="id",
            direction="asc",
            cursor=back_to_2.prev_cursor,
            per_page=3,
        )
        assert [r["id"] for r in back_to_1.items] == [1, 2, 3]
        assert back_to_1.prev_cursor is None
        assert back_to_1.next_cursor is not None

        # Desc order forward and backward
        d1 = await cursor_paginate_query(
            db.table("notes"), order_column="id", direction="desc", per_page=3
        )
        assert [r["id"] for r in d1.items] == [7, 6, 5]
        d2 = await cursor_paginate_query(
            db.table("notes"),
            order_column="id",
            direction="desc",
            cursor=d1.next_cursor,
            per_page=3,
        )
        assert [r["id"] for r in d2.items] == [4, 3, 2]
        d_back = await cursor_paginate_query(
            db.table("notes"),
            order_column="id",
            direction="desc",
            cursor=d2.prev_cursor,
            per_page=3,
        )
        assert [r["id"] for r in d_back.items] == [7, 6, 5]

        # Mapper & to_dict & validation
        mapped = d1.map(lambda r: r["id"])
        assert mapped.to_dict()["items"] == [7, 6, 5]
        with pytest.raises(ValueError, match="direction"):
            await cursor_paginate_query(db.table("notes"), direction="sideways")
        with pytest.raises(ValueError, match="per_page"):
            await cursor_paginate_query(db.table("notes"), per_page=0)
    finally:
        await db.close()


@dataclass
class _DraftNote:
    title: str
    email: str
    published: bool = False
    tag: str = "general"


class _DraftNoteFactory(Factory[_DraftNote]):
    model = _DraftNote

    def definition(self, fake: Any) -> dict[str, Any]:
        return {"title": fake.sentence(), "email": fake.email(), "published": False}


def test_factory_make_determinism_state_sequence_unique() -> None:
    base = _DraftNoteFactory().with_seed(12345)
    run_a = base.count(3).make_many()
    run_b = base.count(3).make_many()
    assert run_a == run_b
    assert isinstance(base.make(), _DraftNote)
    assert len(run_a) == 3

    # Immutability: modifiers do not mutate base factory.
    published = base.state({"published": True}).state(lambda i: {"tag": f"t-{i}"})
    item = published.make()
    assert item.published is True
    assert item.tag == "t-0"
    assert base.make().published is False

    seq_items = (
        Factory.for_model(_DraftNote, lambda f: {"title": f.word(), "email": f.email()})
        .sequence({"tag": "first"}, lambda i: {"tag": f"dyn-{i}"})
        .count(4)
        .make_many()
    )
    assert [n.tag for n in seq_items] == ["first", "dyn-1", "first", "dyn-3"]

    # Unique modifier guarantees distinct values per batch.
    counter = {"n": 0}

    def _cyclic(fake: Any) -> dict[str, Any]:
        counter["n"] += 1
        return {"title": f"title-{counter['n'] % 3}", "email": fake.email()}

    uniq_notes = Factory.for_model(_DraftNote, _cyclic).unique("title").count(3).make_many()
    assert len({n.title for n in uniq_notes}) == 3


async def test_factory_create_raw_table_parents_and_has() -> None:
    db = await _make_notes_db()
    try:
        user_factory = Factory.for_table(
            "users", lambda f: {"name": f.name(), "email": f.email()}
        ).with_seed(7)
        note_factory = Factory.for_table(
            "notes", lambda f: {"title": f.sentence(), "published": 0}
        ).with_seed(11)

        # for_parent(factory) creates parent first and attaches inferred user_id
        child = await note_factory.for_parent(user_factory).create(db=db)
        assert child["user_id"] == 1
        assert await db.table("users").count() == 1
        assert await db.table("notes").count() == 1

        # has(child_factory, count=2) attaches FK from created parent
        owner = await user_factory.has(note_factory, count=2).create(
            db=db, email="has-owner@example.com"
        )
        owner_notes = await db.table("notes").where("user_id", owner["id"]).get()
        assert len(owner_notes) == 2

        # for_parent(existing_row) works for both make() and create()
        made = note_factory.for_parent(owner, foreign_key="user_id").make()
        assert made["user_id"] == owner["id"]
        attached = await note_factory.for_parent(owner, relation="user").create(
            db=db, title="Attached"
        )
        assert attached["user_id"] == owner["id"]

        # Uses karu.db.current() inside App scope when db is omitted.
        app = App(Options(db=db))
        async with app.scope():
            via_scope = await note_factory.for_parent(owner, foreign_key="user_id").create(
                title="ViaScope"
            )
        assert via_scope["user_id"] == owner["id"]

        # Factory.state(**kwargs) and positional dict overrides in make()/create()/create_many()
        styled = user_factory.state(name="Admin User").make()
        assert styled["name"] == "Admin User"
        combined = user_factory.state({"name": "Base"}, email="override@example.com").make()
        assert combined["name"] == "Base"
        assert combined["email"] == "override@example.com"
        made_from_dict = user_factory.make({"name": "Made Dict"}, email="made@example.com")
        assert made_from_dict["name"] == "Made Dict"
        assert made_from_dict["email"] == "made@example.com"
        made_many = user_factory.count(2).make_many({"name": "Made Many"})
        assert len(made_many) == 2
        assert all(row["name"] == "Made Many" for row in made_many)

        from_dict = await user_factory.create(
            {"name": "Dict User", "email": "dict@example.com"}, db=db
        )
        assert from_dict["name"] == "Dict User"
        many_dict = await user_factory.with_seed(99).count(2).create_many({"name": "Batch"}, db=db)
        assert len(many_dict) == 2
        assert all(row["name"] == "Batch" for row in many_dict)
    finally:
        await db.close()


@dataclass(frozen=True, slots=True)
class _PingEvent:
    label: str


class _PkgWithSeeder:
    def register(self, r: Any) -> None:
        r.seeders(seeder("pkg_seed", lambda db: db.table("log").insert({"msg": "pkg"})))


async def test_seeder_order_filter_mute_and_db_seed_command() -> None:
    db = await _make_notes_db()
    await db.exec("CREATE TABLE log (id INTEGER PRIMARY KEY AUTOINCREMENT, msg TEXT NOT NULL)")
    seen_events: list[str] = []
    model_muted_calls: list[bool] = []

    @contextmanager
    def _fake_model_muted() -> Any:
        model_muted_calls.append(True)
        yield

    fake_model_mod = types.ModuleType("karu.model")
    setattr(fake_model_mod, "muted", _fake_model_muted)  # noqa: B010

    try:
        app_seed = seeder("app_seed", lambda d: d.table("log").insert({"msg": "app"}))

        async def _emitting_seed(d: DB) -> None:
            await app.events.dispatch(_PingEvent("boom"))
            await d.table("log").insert({"msg": "ev"})

        app = App(
            Options(
                env=Env({"APP_ENV": "testing"}),
                db=db,
                packages=(_PkgWithSeeder(),),
                seeders=(app_seed, seeder("ev_seed", _emitting_seed)),
                listeners=((_PingEvent, lambda e: seen_events.append(e.label)),),
            )
        )

        # Package seeders run before app seeders.
        assert [s.name for s in app.seeders] == ["pkg_seed", "app_seed", "ev_seed"]
        ran = await app.seeder().run()
        assert ran == ["pkg_seed", "app_seed", "ev_seed"]
        assert [r["msg"] for r in await db.table("log").order_by("id", "asc").get()] == [
            "pkg",
            "app",
            "ev",
        ]
        assert seen_events == ["boom"]

        # mute_events mutes app.events and karu.model.muted() when loaded.
        seen_events.clear()
        prev_mod = sys.modules.get("karu.model")
        sys.modules["karu.model"] = fake_model_mod
        try:
            await SeedRunner(db, app.seeders, mute_events=True, events=app.events).run(
                only="ev_seed"
            )
        finally:
            if prev_mod is None:
                sys.modules.pop("karu.model", None)
            else:
                sys.modules["karu.model"] = prev_mod
        assert seen_events == []
        assert model_muted_calls == [True]

        with pytest.raises(KeyError):
            await app.seeder().run(only="does_not_exist")

        # Built-in command wiring: default_commands only, not standalone_commands.
        assert any(c.name == "db:seed" for c in default_commands())
        assert all(c.name != "db:seed" for c in standalone_commands())

        # CLI db:seed runs named seeder via --seeder and --class.
        async with TestClient(app) as client:
            res = await client.command().run("db:seed", "--seeder=app_seed")
            assert res.exit_code == 0
            assert "Seeded: app_seed" in res.output

            res_cls = await client.command().run("db:seed", "--class", "pkg_seed")
            assert res_cls.exit_code == 0

            res_missing = await client.command().run("db:seed", "--seeder=nope")
            assert res_missing.exit_code == 1

        # Production guard refuses without --force, runs with --force.
        prod_app = App(
            Options(
                config=Config(app=AppConfig(env="production")),
                db=db,
                seeders=(app_seed,),
            )
        )
        async with TestClient(prod_app) as client:
            cancelled = await client.command().answer("n").run("db:seed")
            assert cancelled.exit_code == 1
            forced = await client.command().run("db:seed", "--force")
            assert forced.exit_code == 0
    finally:
        await db.close()


class _Alpha:
    pass


class _Beta:
    pass


def test_app_boot_validates_seeders_and_morphs() -> None:
    s1 = seeder("dup", lambda _db: None)
    s2 = seeder("dup", lambda _db: None)
    with pytest.raises(StartupError, match="Duplicate seeder name"):
        App(Options(seeders=(s1, s2)))

    class _BadPkgA:
        def register(self, r: Any) -> None:
            r.morphs({"item": _Alpha})

    class _BadPkgB:
        def register(self, r: Any) -> None:
            r.morphs({"item": _Beta})

    with pytest.raises(StartupError, match="Conflicting morph alias"):
        App(Options(packages=(_BadPkgA(), _BadPkgB())))

    with pytest.raises(StartupError, match="Conflicting morph aliases"):
        App(Options(morphs={"a": _Alpha, "b": _Alpha}))

    ok_app = App(Options(morphs={"alpha": _Alpha}))
    assert ok_app.morphs["alpha"] is _Alpha
    with pytest.raises(TypeError):
        cast(dict[str, Any], ok_app.morphs)["beta"] = _Beta
