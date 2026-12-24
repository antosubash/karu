"""Comprehensive tests for karu.model core: dataclass ORM, CRUD, soft deletes, events, query."""

from __future__ import annotations

import warnings
from collections import deque
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, ClassVar

import pytest

from karu import model
from karu._internal.errors import NotFoundError
from karu._internal.json import SecretStr, Sometimes, decode_json, encode_json_str
from karu._internal.protocols import RouteKeyable
from karu.app import App
from karu.config.models import AppConfig, Config, DatabaseConfig
from karu.crypt import Encrypted, generate_key
from karu.db import DB, MultipleRowsError, QueryEvent, UniqueViolationError, open_db
from karu.factory import Factory
from karu.options import Options, Routes
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, json_response


@model.dataclass(kw_only=True, slots=True)
class User(model.Model):
    __table__ = "users"
    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    password_hash: Annotated[str, model.hidden()] = ""
    api_secret: Annotated[Encrypted[str] | None, model.encrypted()] = None
    note: Annotated[str | None, model.encrypted()] = None
    meta: Annotated[dict[str, Any] | None, model.json_col()] = None
    balance: Decimal = Decimal("0.00")
    is_active: bool = True
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


@model.dataclass(kw_only=True, slots=True)
class UuidItem(model.Model):
    id: Annotated[str | None, model.uuid7_pk()] = None
    title: str


@model.dataclass(kw_only=True, slots=True)
class UlidCategory(model.Model):
    id: Annotated[str | None, model.ulid_pk()] = None
    name: str


@model.dataclass(kw_only=True, slots=True)
class SlugArticle(model.Model):
    __table__ = "articles"
    __route_key__: ClassVar[str | None] = "slug"
    id: Annotated[int | None, model.pk()] = None
    slug: str
    title: str
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


@model.dataclass(kw_only=True, slots=True)
class PlainSlottedRecord:
    __table__ = "plain_records"
    id: Annotated[int | None, model.pk()] = None
    label: str


@model.dataclass(kw_only=True, slots=True)
class HookedUser(model.Model):
    __table__ = "hooked_users"
    id: Annotated[int | None, model.pk()] = None
    name: str
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    log: ClassVar[list[str]] = []

    def before_create(self) -> None:
        self.log.append(f"before_create:{self.name}")

    def after_create(self) -> None:
        self.log.append(f"after_create:{self.name}")

    def before_update(self) -> None:
        self.log.append(f"before_update:{self.name}")

    def after_update(self) -> None:
        self.log.append(f"after_update:{self.name}")

    def before_delete(self) -> None:
        self.log.append(f"before_delete:{self.name}")

    def after_delete(self) -> None:
        self.log.append(f"after_delete:{self.name}")

    def before_restore(self) -> None:
        self.log.append(f"before_restore:{self.name}")

    def after_restore(self) -> None:
        self.log.append(f"after_restore:{self.name}")


def _make_config() -> Config:
    return Config(
        app=AppConfig(name="model-test", env="testing", key=SecretStr(generate_key())),
        database=DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")),
    )


async def _create_schema(db: DB) -> None:
    await db.exec(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL DEFAULT '',
            api_secret TEXT,
            note TEXT,
            meta TEXT,
            balance TEXT NOT NULL DEFAULT '0.00',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT,
            updated_at TEXT,
            deleted_at TEXT
        )
        """
    )
    await db.exec("CREATE TABLE uuid_items (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
    await db.exec("CREATE TABLE ulid_categories (id TEXT PRIMARY KEY, name TEXT NOT NULL)")
    await db.exec(
        """
        CREATE TABLE articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            deleted_at TEXT
        )
        """
    )
    await db.exec(
        "CREATE TABLE plain_records (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL)"
    )
    await db.exec(
        """
        CREATE TABLE hooked_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            deleted_at TEXT
        )
        """
    )


async def _make_app() -> tuple[App, DB]:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_schema(db)
    app = App(Options(config=_make_config(), db=db))
    return app, db


def test_table_name_inference_and_specs() -> None:
    assert model.model_spec(UuidItem).table == "uuid_items"
    assert model.model_spec(UlidCategory).table == "ulid_categories"
    assert model.model_spec(User).table == "users"
    assert model.model_spec(User).primary_key == "id"
    assert "password_hash" in User._karu_hidden_fields
    assert "api_secret" in model.model_spec(User).encrypted_fields
    assert "note" in model.model_spec(User).encrypted_fields
    assert "meta" in model.model_spec(User).json_fields


def test_model_without_pk_raises() -> None:
    with pytest.raises(ValueError, match="primary key"):

        @model.dataclass
        class Broken:
            name: str


def test_non_model_type_raises() -> None:
    with pytest.raises(TypeError, match=r"not a @karu\.model\.dataclass"):
        model.model_spec(dict)


async def test_uuid7_ulid_and_plain_slotted_pks() -> None:
    app, db = await _make_app()
    async with app.scope():
        item = await model.create(UuidItem, {"title": "First"})
        assert item.id is not None and len(item.id) == 36
        assert item.id[14] == "7"

        cat = await model.create(UlidCategory, {"name": "Tools"})
        assert cat.id is not None and len(cat.id) == 26
        assert cat.id == cat.id.lower()

        plain = await model.create(PlainSlottedRecord, {"label": "ok"})
        assert plain.id == 1
        assert plain.label == "ok"
        found = await model.find(PlainSlottedRecord, plain.id)
        assert found == plain
    await db.close()


async def test_is_same_checks_type_pk_and_db_identity() -> None:
    app, db1 = await _make_app()
    db2 = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_schema(db2)
    async with app.scope():
        u1 = await model.create(User, {"name": "Ada", "email": "ada@example.com"}, db=db1)
        u1_copy = await model.find(User, u1.id, db=db1)
        u2 = await model.create(User, {"name": "Ada", "email": "ada@example.com"}, db=db2)
        u_new_a = User(name="New", email="n@example.com")
        u_new_b = User(name="New", email="n@example.com")
        other = await model.create(PlainSlottedRecord, {"label": "x"}, db=db1)

        assert u1.is_same(u1_copy) is True
        assert model.is_same(u1, u2) is False
        assert u_new_a.is_same(u_new_b) is False
        assert u1.is_same(other) is False
        assert u1.is_same(None) is False
    await db1.close()
    await db2.close()


async def test_crud_roundtrip_datetime_decimal_bool_json_werror() -> None:
    app, db = await _make_app()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        async with app.scope():
            user = await model.create(
                User,
                {
                    "name": "Ada",
                    "email": "ada@example.com",
                    "balance": Decimal("123.45"),
                    "is_active": False,
                    "meta": {"role": "admin", "tags": ["py", "db"]},
                },
            )
            assert user.id == 1
            assert isinstance(user.created_at, datetime) and user.created_at.tzinfo == UTC
            assert isinstance(user.updated_at, datetime) and user.updated_at.tzinfo == UTC
            assert user.balance == Decimal("123.45")
            assert user.is_active is False
            assert user.meta == {"role": "admin", "tags": ["py", "db"]}

            # update with Sometimes[T] skipping UNSET fields
            updated = await model.update(
                user,
                {"name": "Ada Lovelace", "email": Sometimes(), "balance": Decimal("200.00")},
            )
            assert updated.name == "Ada Lovelace"
            assert updated.email == "ada@example.com"
            assert updated.balance == Decimal("200.00")

            # save() inserts unhydrated instances even when PK is set (_karu_db_id is None)
            new_u = User(name="Grace", email="grace@example.com", balance=Decimal("50.10"))
            saved_new = await model.save(new_u)
            assert saved_new.id == 2
            with pytest.raises(UniqueViolationError):
                await model.save(User(id=saved_new.id, name="Dup", email="dup@example.com"))

            # save() with existing _karu_db_id updates
            reloaded = await model.find_or_fail(User, saved_new.id)
            object.__setattr__(reloaded, "name", "Rear Admiral Grace")
            after_save = await model.save(reloaded)
            assert after_save.name == "Rear Admiral Grace"

            # replicate clears PK & timestamps
            cloned = model.replicate(after_save, omit=("email",))
            assert cloned.id is None
            assert cloned.created_at is None
            assert cloned.updated_at is None
            assert cloned.name == "Rear Admiral Grace"
            assert cloned._karu_db_id is None

            # insert_many & upsert
            inserted = await model.insert_many(
                User,
                [
                    {"name": "A", "email": "a@example.com"},
                    {"name": "B", "email": "b@example.com"},
                ],
            )
            assert inserted == 2
            await model.upsert(
                User,
                [
                    {"name": "A-updated", "email": "a@example.com"},
                    {"name": "C", "email": "c@example.com"},
                ],
                conflict_cols=("email",),
                update_cols=("name",),
            )
            row_a = await model.query(User).where("email", "a@example.com").first_or_fail()
            assert row_a.name == "A-updated"
            assert await model.query(User).where("email", "c@example.com").exists() is True
    await db.close()


async def test_refresh_and_fresh_use_writer_and_404_when_missing() -> None:
    app, db = await _make_app()
    replica = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    db.read_engines = (replica.primary_engine,)
    events: list[QueryEvent] = []
    db.on_query(events.append)
    try:
        async with app.scope():
            user = await model.create(User, {"name": "Ada", "email": "ada@example.com"})
            events.clear()
            fresh_u = await model.fresh(user)
            assert fresh_u is not None and fresh_u.is_same(user)
            assert events and all(not e.is_replica for e in events)

            events.clear()
            refreshed = await model.refresh(user)
            assert refreshed.is_same(user)
            assert events and all(not e.is_replica for e in events)

            await model.delete(user, force=True)
            assert await model.fresh(user) is None
            with pytest.raises(NotFoundError) as exc_info:
                await model.refresh(user)
            assert exc_info.value.status_code == 404
            with pytest.raises(NotFoundError):
                await model.find_or_fail(User, user.id)
    finally:
        db.read_engines = ()
        await replica.close()
        await db.close()


async def test_soft_deletes_restore_and_force_delete() -> None:
    app, db = await _make_app()
    async with app.scope():
        u = await model.create(User, {"name": "Temp", "email": "temp@example.com"})
        assert await model.delete(u) is True
        assert await model.find(User, u.id) is None
        assert await model.query(User).count() == 0
        assert await model.query(User).with_trashed().count() == 1
        assert await model.query(User).only_trashed().count() == 1

        trashed = await model.query(User).only_trashed().first_or_fail()
        assert trashed.deleted_at is not None

        restored = await model.restore(trashed)
        assert restored.deleted_at is None
        assert await model.find(User, u.id) is not None

        assert await model.delete(restored, force=True) is True
        assert await model.query(User).with_trashed().count() == 0

        plain = await model.create(PlainSlottedRecord, {"label": "no-soft"})
        with pytest.raises(ValueError, match="does not support soft deletes"):
            await model.restore(plain)
    await db.close()


async def test_mandatory_lookup_and_conditional_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    app, db = await _make_app()
    async with app.scope():
        with pytest.raises(ValueError, match="non-empty lookup"):
            await model.first_or_create(User, {})
        with pytest.raises(ValueError, match="non-empty lookup"):
            await model.update_or_create(User, {})
        with pytest.raises(ValueError, match="non-empty lookup"):
            await model.update_or_insert(User, {})

        u1, created1 = await model.first_or_create(
            User, {"email": "r1@example.com"}, {"name": "First"}
        )
        assert created1 is True and u1.name == "First"
        u2, created2 = await model.first_or_create(
            User, {"email": "r1@example.com"}, {"name": "Ignored"}
        )
        assert created2 is False and u2.id == u1.id and u2.name == "First"

        u3, created3 = await model.update_or_create(
            User, {"email": "r2@example.com"}, {"name": "Init"}
        )
        assert created3 is True and u3.name == "Init"
        u4, created4 = await model.update_or_create(
            User, {"email": "r2@example.com"}, {"name": "Updated"}
        )
        assert created4 is False and u4.id == u3.id and u4.name == "Updated"

        assert (
            await model.update_or_insert(User, {"email": "r3@example.com"}, {"name": "New"}) is True
        )
        assert (
            await model.update_or_insert(User, {"email": "r3@example.com"}, {"name": "Changed"})
            is False
        )
        r3 = await model.query(User).where("email", "r3@example.com").first_or_fail()
        assert r3.name == "Changed"

        # Simulate UniqueViolationError race in first_or_create
        from karu.model import crud as crud_mod

        real_create = crud_mod.create

        async def racing_create(cls: Any, data: Any, *, db: Any = None) -> Any:
            await real_create(cls, data, db=db)
            raise UniqueViolationError("simulated race")

        monkeypatch.setattr(crud_mod, "create", racing_create)
        raced_u, raced_created = await model.first_or_create(
            User, {"email": "race@example.com"}, {"name": "Winner"}
        )
        assert raced_created is False
        assert raced_u.email == "race@example.com"
        assert raced_u.name == "Winner"
    await db.close()


async def test_hooks_app_events_and_muted() -> None:
    app, db = await _make_app()
    seen_events: list[str] = []
    app.events.listen(model.Creating, lambda e: seen_events.append(f"Creating:{e.model.name}"))
    app.events.listen(model.Created, lambda e: seen_events.append(f"Created:{e.model.name}"))
    app.events.listen(model.Updating, lambda e: seen_events.append(f"Updating:{e.model.name}"))
    app.events.listen(model.Updated, lambda e: seen_events.append(f"Updated:{e.model.name}"))
    app.events.listen(model.Deleting, lambda e: seen_events.append(f"Deleting:{e.model.name}"))
    app.events.listen(model.Deleted, lambda e: seen_events.append(f"Deleted:{e.model.name}"))
    app.events.listen(model.Restoring, lambda e: seen_events.append(f"Restoring:{e.model.name}"))
    app.events.listen(model.Restored, lambda e: seen_events.append(f"Restored:{e.model.name}"))
    HookedUser.log.clear()

    async with app.scope():
        hu = await model.create(HookedUser, {"name": "Lin"})
        hu = await model.update(hu, {"name": "Lin2"})
        await model.delete(hu)
        await model.restore(hu)

        assert "before_create:Lin" in HookedUser.log
        assert "after_create:Lin" in HookedUser.log
        assert "before_update:Lin" in HookedUser.log
        assert "after_update:Lin2" in HookedUser.log
        assert "before_delete:Lin2" in HookedUser.log
        assert "after_delete:Lin2" in HookedUser.log
        assert "before_restore:Lin2" in HookedUser.log
        assert "after_restore:Lin2" in HookedUser.log
        assert seen_events == [
            "Creating:Lin",
            "Created:Lin",
            "Updating:Lin",
            "Updated:Lin2",
            "Deleting:Lin2",
            "Deleted:Lin2",
            "Restoring:Lin2",
            "Restored:Lin2",
        ]

        HookedUser.log.clear()
        seen_events.clear()
        with model.muted(HookedUser):
            assert model.is_muted(HookedUser) is True
            assert model.is_muted(User) is False
            await model.create(HookedUser, {"name": "Silent"})
        assert HookedUser.log == []
        assert seen_events == []
        assert model.is_muted(HookedUser) is False
    await db.close()


async def test_hidden_and_encrypted_fields_security() -> None:
    app, db = await _make_app()
    async with app.scope():
        u = await model.create(
            User,
            {
                "name": "Sec",
                "email": "sec@example.com",
                "password_hash": "super-secret-hash",
                "api_secret": "sk-live-123",
                "note": "private-note",
            },
        )
        raw = await db.table("users").where("id", u.id).first()
        assert raw is not None
        assert raw["api_secret"] != "sk-live-123"
        assert str(raw["api_secret"]).startswith("v1.")
        assert raw["note"] != "private-note"
        assert str(raw["note"]).startswith("v1.")

        hydrated = await model.find_or_fail(User, u.id)
        assert isinstance(hydrated.api_secret, Encrypted)
        assert hydrated.api_secret.value == "sk-live-123"
        assert hydrated.note == "private-note"

        # Encrypted[T] must fail closed in JSON encoding
        with pytest.raises(TypeError, match="Refusing to serialize secret"):
            encode_json_str(hydrated)

        # Model without Encrypted[T] omits hidden() fields
        plain_u = User(
            id=99,
            name="Pub",
            email="pub@example.com",
            password_hash="never-expose",
            api_secret=None,
        )
        encoded = decode_json(encode_json_str(plain_u))
        assert "password_hash" not in encoded
        assert encoded["name"] == "Pub"
        for rows in (iter([plain_u]), reversed([plain_u]), deque([plain_u])):
            assert decode_json(encode_json_str(rows)) == [encoded]
    await db.close()


async def test_from_route_and_route_keyable_url_for() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_schema(db)

    async def show_user(req: Request) -> Any:
        u = await model.from_route(User, req)
        return json_response({"id": u.id, "name": u.name})

    async def show_article(req: Request) -> Any:
        a = await model.from_route(SlugArticle, req, param="slug")
        return json_response({"id": a.id, "slug": a.slug})

    def setup_routes(r: Router) -> None:
        r.get("/users/{user}", show_user).name("users.show")
        r.get("/articles/{slug}", show_article).name("articles.show")

    app = App(
        Options(
            config=_make_config(),
            db=db,
            routes=Routes(bare=setup_routes),
        )
    )
    client = TestClient(app)
    try:
        async with client:
            async with app.scope():
                u = await model.create(User, {"name": "Ada", "email": "ada@example.com"})
                a = await model.create(SlugArticle, {"slug": "hello-karu", "title": "Hello"})
                assert isinstance(u, RouteKeyable)
                assert app.urls.route("users.show", user=u) == f"http://localhost/users/{u.id}"
                assert app.urls.route("articles.show", a) == "http://localhost/articles/hello-karu"

            ok = await client.get(f"/users/{u.id}")
            assert ok.status_code == 200 and ok.json()["name"] == "Ada"

            bad_int = await client.get("/users/abc")
            assert bad_int.status_code == 404

            ok_art = await client.get("/articles/hello-karu")
            assert ok_art.status_code == 200 and ok_art.json()["slug"] == "hello-karu"

            async with app.scope():
                await model.delete(u)
            deleted_resp = await client.get(f"/users/{u.id}")
            assert deleted_resp.status_code == 404
    finally:
        await db.close()


async def test_factory_and_model_query_features() -> None:
    app, db = await _make_app()
    user_factory = Factory.for_model(
        User, lambda fake: {"name": fake.name(), "email": fake.email()}
    ).unique("email")

    async with app.scope():
        built = user_factory.make(name="Local")
        assert isinstance(built, User) and built.id is None and built.name == "Local"

        created_list = await user_factory.count(10).create_many(db=db)
        assert len(created_list) == 10
        assert all(isinstance(u, User) and u.id is not None for u in created_list)

        q = model.query(User)
        assert q.lock_for_update()._force_writer is True
        assert q.use_writer()._force_writer is True

        p1 = await q.order_by("id", "asc").paginate(page=1, per_page=4)
        assert p1.total == 10 and len(p1.items) == 4
        assert all(isinstance(u, User) for u in p1.items)

        sp = await q.order_by("id", "asc").simple_paginate(page=3, per_page=4)
        assert len(sp.items) == 2 and sp.has_more is False

        cp1 = await q.cursor_paginate(per_page=4)
        assert len(cp1.items) == 4 and cp1.next_cursor is not None
        cp2 = await q.cursor_paginate(cursor=cp1.next_cursor, per_page=4)
        assert len(cp2.items) == 4
        assert cp2.items[0].id is not None and cp1.items[-1].id is not None
        assert cp2.items[0].id > cp1.items[-1].id

        target = created_list[0]
        assert await model.unique_exists(User, "email", target.email) is True
        assert await model.unique_exists(User, "email", target.email, ignore_id=target.id) is False
        assert await model.record_exists(User, "email", target.email) is True
        await model.delete(target)
        assert await model.record_exists(User, "email", target.email) is False
        assert await model.unique_exists(User, "email", target.email) is True

        # sole() raises MultipleRowsError on >1 row
        with pytest.raises(MultipleRowsError):
            await model.query(User).sole()

        # chunk & cursor
        seen_ids: list[int | None] = []
        await (
            model.query(User)
            .order_by("id", "asc")
            .chunk(3, lambda b: seen_ids.extend(u.id for u in b))
        )
        assert len(seen_ids) == 9

        cursor_count = 0
        async with model.query(User).cursor() as it:
            async for row_obj in it:
                assert isinstance(row_obj, User)
                cursor_count += 1
        assert cursor_count == 9
    await db.close()
