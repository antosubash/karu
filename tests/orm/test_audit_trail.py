"""Tests for automatic field-level ORM audit trail, AuditFake, and store contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu import App, AuditConfig, Options, Routes, SecretStr, audit, db, orm
from karu.audit import AuditStore, DatabaseAuditStore, MemoryAuditStore, audit_migration
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.testing import TestClient, postgres_schema, two_apps
from karu.testing.contracts import contract_audit_store
from karu.web import Request, Response, json_response


class _Base(orm.Model, DeclarativeBase):
    pass


class _User(orm.Timestamps, _Base):
    __tablename__ = "audit_test_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="hashed")

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


class _Article(orm.Auditable, orm.SoftDeletes, orm.Timestamps, _Base):
    __tablename__ = "audit_test_articles"
    __audit_exclude__: ClassVar[tuple[str, ...]] = ("internal_counter",)
    __audit_redact__: ClassVar[tuple[str, ...]] = ("reviewer_note",)

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    status: Mapped[str] = mapped_column(default="draft")
    internal_counter: Mapped[int] = mapped_column(default=0)
    reviewer_note: Mapped[str | None] = mapped_column(default=None)
    secret_code: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
    api_token: Mapped[SecretStr | None] = mapped_column(orm.EncryptedText(SecretStr), default=None)
    meta: Mapped[dict[str, object] | None] = mapped_column(orm.Json, default=None)


class _NamedEntity(orm.Auditable, orm.Uuid7Key, _Base):
    __tablename__ = "audit_test_named"
    __audit_type__: ClassVar[str] = "billing.invoice"

    amount: Mapped[int]


class _PlainNote(_Base):
    __tablename__ = "audit_test_notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    body: Mapped[str]


class _OptOutNote(_Base):
    __tablename__ = "audit_test_opt_out"
    __audit__: ClassVar[bool] = False

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    body: Mapped[str]


async def _create_tables(schema: Schema) -> None:
    def _users(bp: Blueprint) -> None:
        bp.id()
        bp.string("email", 255)
        bp.string("password", 255)
        bp.timestamps_tz()

    def _articles(bp: Blueprint) -> None:
        bp.id()
        bp.string("title", 255)
        bp.string("status", 64)
        bp.integer("internal_counter")
        bp.string("reviewer_note", 255).nullable()
        bp.string("secret_code", 255).nullable()
        bp.text("api_token").nullable()
        bp.json("meta").nullable()
        bp.soft_deletes_tz()
        bp.timestamps_tz()

    def _named(bp: Blueprint) -> None:
        bp.uuid().primary()
        bp.integer("amount")

    def _notes(bp: Blueprint) -> None:
        bp.id()
        bp.string("body", 255)

    def _opt_out(bp: Blueprint) -> None:
        bp.id()
        bp.string("body", 255)

    await schema.create("audit_test_users", _users)
    await schema.create("audit_test_articles", _articles)
    await schema.create("audit_test_named", _named)
    await schema.create("audit_test_notes", _notes)
    await schema.create("audit_test_opt_out", _opt_out)


_TEST_MIGRATION = Migration(name="0001_audit_test_tables", up=_create_tables)


def _make_options(
    *,
    audit_cfg: AuditConfig | bool | None = True,
    audit_store: AuditStore | None = None,
    routes: Routes | None = None,
    log_secret_keys: tuple[str, ...] = (),
) -> Options:
    return Options(
        env=read_testing_env({"APP_KEY": generate_key(), "DB_URL": "sqlite+aiosqlite:///:memory:"}),
        migrations=(audit_migration(), _TEST_MIGRATION),
        users=ModelUsers(_User),
        audit=audit_cfg,
        audit_store=audit_store,
        routes=routes if routes is not None else Routes(),
        log_secret_keys=log_secret_keys,
    )


async def test_memory_audit_store_contract() -> None:
    await contract_audit_store(MemoryAuditStore())


async def test_database_audit_store_contract_sqlite() -> None:
    app = App(_make_options())
    async with app:
        await app.migrator().run()
        await contract_audit_store(DatabaseAuditStore(app))


async def test_database_audit_store_contract_postgres() -> None:
    async with postgres_schema() as url:
        opts = Options(
            env=read_testing_env({"APP_KEY": generate_key(), "DB_URL": url}),
            migrations=(audit_migration(),),
            audit=True,
        )
        app = App(opts)
        async with app:
            await app.migrator().run()
            await contract_audit_store(DatabaseAuditStore(app))


async def test_create_update_soft_delete_restore_and_force_delete() -> None:
    app = App(_make_options())
    async with app:
        await app.migrator().run()
        async with app.scope():
            # 1. Create (DB-assigned autoincrement PK resolved in after_flush_postexec)
            async with db.session() as session:
                article = _Article(title="First Draft", status="draft")
                session.add(article)
            assert article.id is not None

            # 2. Update
            async with db.session() as session:
                loaded = await session.get_one(_Article, article.id)
                loaded.title = "Published Title"
                loaded.status = "published"

            # 3. Soft delete
            async with db.session() as session:
                loaded = await session.get_one(_Article, article.id)
                await session.delete(loaded)

            # 4. Restore
            async with db.session() as session:
                loaded = await session.scalar(
                    sa.select(_Article)
                    .where(_Article.id == article.id)
                    .execution_options(with_trashed=True)
                )
                assert loaded is not None
                loaded.deleted_at = None

            # 5. Hard (force) delete
            async with db.session() as session:
                loaded = await session.get_one(_Article, article.id)
                await orm.force_delete(session, loaded)

            history = await audit.for_entity(_Article, article.id)
            assert [e.action for e in history] == [
                "delete",
                "restore",
                "soft_delete",
                "update",
                "create",
            ]
            # Check create resolved PK and field values
            create_entry = history[-1]
            assert create_entry.entity_type == "_Article"
            assert create_entry.entity_id == str(article.id)
            assert create_entry.changes["title"] == {"old": None, "new": "First Draft"}
            assert create_entry.changes["status"] == {"old": None, "new": "draft"}

            # Check update diff has only changed fields
            update_entry = history[-2]
            assert update_entry.changes == {
                "title": {"old": "First Draft", "new": "Published Title"},
                "status": {"old": "draft", "new": "published"},
            }

            # Check soft_delete & restore
            assert history[-3].changes["deleted_at"]["old"] is None
            assert history[-3].changes["deleted_at"]["new"] is not None
            assert history[-4].changes["deleted_at"]["old"] is not None
            assert history[-4].changes["deleted_at"]["new"] is None

            # Check hard delete captured old snapshot
            delete_entry = history[0]
            assert delete_entry.changes["title"] == {"old": "Published Title", "new": None}


async def test_redaction_exclusion_and_noop_updates() -> None:
    app = App(_make_options(log_secret_keys=("custom_secret",)))
    async with app:
        await app.migrator().run()
        async with app.scope():
            async with db.session() as session:
                article = _Article(
                    title="Secret Doc",
                    internal_counter=1,
                    reviewer_note="sensitive-note",
                    secret_code="hidden-123",
                    api_token=SecretStr("tok_live_abc"),
                    meta={"custom_secret": "s3cr3t", "public": "ok"},
                )
                session.add(article)

            # Update only an excluded field -> no audit entry should be emitted
            async with db.session() as session:
                loaded = await session.get_one(_Article, article.id)
                loaded.internal_counter = 2

            # Update redacted fields -> recorded as [REDACTED]
            async with db.session() as session:
                loaded = await session.get_one(_Article, article.id)
                loaded.reviewer_note = "new-sensitive-note"
                loaded.secret_code = "hidden-456"
                loaded.api_token = SecretStr("tok_live_xyz")

            entries = await audit.for_entity(_Article, article.id)
            assert len(entries) == 2
            created = entries[1]
            assert "internal_counter" not in created.changes
            assert "updated_at" not in created.changes
            assert created.changes["reviewer_note"] == {"old": None, "new": "[REDACTED]"}
            assert created.changes["secret_code"] == {"old": None, "new": "[REDACTED]"}
            assert created.changes["api_token"] == {"old": None, "new": "[REDACTED]"}
            assert created.changes["meta"] == {
                "old": None,
                "new": {"custom_secret": "[REDACTED]", "public": "ok"},
            }

            updated = entries[0]
            assert updated.changes == {
                "reviewer_note": {"old": "[REDACTED]", "new": "[REDACTED]"},
                "secret_code": {"old": "[REDACTED]", "new": "[REDACTED]"},
                "api_token": {"old": "[REDACTED]", "new": "[REDACTED]"},
            }


async def test_transactional_rollback_reverts_audit_entries() -> None:
    app = App(_make_options())
    async with app:
        await app.migrator().run()
        async with app.scope():
            with pytest.raises(RuntimeError, match="boom"):
                async with db.session() as session:
                    session.add(_Article(title="Will Rollback"))
                    await session.flush()
                    raise RuntimeError("boom")

            entries = await audit.list()
            assert entries == []


async def test_actor_request_id_and_clock_correlation() -> None:
    from karu.auth import Authenticate
    from karu.session import StartSession

    def _web(router: Router) -> None:
        async def create_article(_request: Request) -> Response:
            async with db.session() as session:
                art = _Article(title="Via HTTP")
                session.add(art)
            return json_response({"id": art.id})

        router.post("/articles", create_article).middleware(StartSession(), Authenticate())

    opts = _make_options(routes=Routes(web=_web))
    async with TestClient(opts) as client:
        await client.app.migrator().run()
        frozen = datetime(2026, 6, 15, 10, 30, 0, tzinfo=UTC)
        client.travel(frozen)

        async with client.app.scope(), db.session() as session:
            actor = _User(email="alice@example.com")
            session.add(actor)

        resp = (
            await client.acting_as(actor).post(
                "/articles",
                headers={"X-Request-Id": "req-corr-999"},
            )
        ).assert_ok()
        art_id = resp.json()["id"]

        async with client.app.scope():
            entries = await audit.for_entity(_Article, art_id)
            assert len(entries) == 1
            entry = entries[0]
            assert entry.user_id == str(actor.id)
            assert entry.request_id == "req-corr-999"
            assert entry.created_at == frozen


async def test_opt_in_vs_all_mode_custom_type_and_paused() -> None:
    # Opt-in mode: _PlainNote is ignored, _NamedEntity uses custom __audit_type__
    app_opt_in = App(_make_options(audit_cfg=AuditConfig(mode="opt_in")))
    async with app_opt_in:
        await app_opt_in.migrator().run()
        async with app_opt_in.scope():
            async with db.session() as session:
                session.add(_PlainNote(body="ignored"))
                inv = _NamedEntity(amount=500)
                session.add(inv)
            with audit.paused():
                async with db.session() as session:
                    session.add(_NamedEntity(amount=999))

            entries = await audit.list()
            assert len(entries) == 1
            assert entries[0].entity_type == "billing.invoice"
            assert entries[0].entity_id == str(inv.id)

    # All mode: _PlainNote is audited, _OptOutNote (__audit__ = False) is skipped
    app_all = App(_make_options(audit_cfg=AuditConfig(mode="all")))
    async with app_all:
        await app_all.migrator().run()
        async with app_all.scope():
            async with db.session() as session:
                session.add(_PlainNote(body="tracked"))
                session.add(_OptOutNote(body="skipped"))

            entries = await audit.list()
            assert len(entries) == 1
            assert entries[0].entity_type == "_PlainNote"


async def test_per_app_isolation_and_audit_fake() -> None:
    async with two_apps(
        lambda: _make_options(audit_store=MemoryAuditStore()),
    ) as pair:
        await pair.a.app.migrator().run()
        await pair.b.app.migrator().run()

        async with pair.a.app.scope(), db.session() as session:
            session.add(_Article(title="Only In App 1"))

        async with pair.a.app.scope():
            assert len(await audit.list()) == 1
        async with pair.b.app.scope():
            assert await audit.list() == []

        # AuditFake swaps manager and asserts recorded entries
        with pair.b.fake_audit() as fake:
            fake.assert_nothing_recorded()
            async with pair.b.app.scope(), db.session() as session:
                art = _Article(title="In Fake")
                session.add(art)
            fake.assert_recorded(_Article, action="create", entity_id=art.id, fields=("title",))
            fake.assert_not_recorded(_Article, action="delete")
            fake.clear()
            fake.assert_nothing_recorded()


class _Folder(orm.Auditable, _Base):
    __tablename__ = "audit_test_folders"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    items: Mapped[list[_FolderItem]] = relationship(
        back_populates="folder",
        cascade="all, delete-orphan",
        default_factory=list,
    )


class _FolderItem(orm.Auditable, _Base):
    __tablename__ = "audit_test_folder_items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    label: Mapped[str]
    folder_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("audit_test_folders.id"), default=None
    )
    folder: Mapped[_Folder | None] = relationship(back_populates="items", default=None)


class _CompositeEntry(orm.Auditable, _Base):
    __tablename__ = "audit_test_composite"

    tenant_code: Mapped[str] = mapped_column(primary_key=True)
    item_code: Mapped[str] = mapped_column(primary_key=True)
    quantity: Mapped[int]


async def _create_rel_tables(schema: Schema) -> None:
    def _folders(bp: Blueprint) -> None:
        bp.id()
        bp.string("name", 120)

    def _folder_items(bp: Blueprint) -> None:
        bp.id()
        bp.string("label", 120)
        bp.big_integer("folder_id").nullable()

    def _composite(bp: Blueprint) -> None:
        bp.string("tenant_code", 64)
        bp.string("item_code", 64)
        bp.integer("quantity")
        bp.primary(["tenant_code", "item_code"])

    await schema.create("audit_test_folders", _folders)
    await schema.create("audit_test_folder_items", _folder_items)
    await schema.create("audit_test_composite", _composite)


_REL_MIGRATION = Migration(name="0002_audit_rel_tables", up=_create_rel_tables)


async def test_relationship_fk_updates_cascade_delete_composite_pk_and_savepoint() -> None:
    opts = Options(
        env=read_testing_env({"APP_KEY": generate_key(), "DB_URL": "sqlite+aiosqlite:///:memory:"}),
        migrations=(audit_migration(), _REL_MIGRATION),
        audit=True,
    )
    app = App(opts)
    async with app:
        await app.migrator().run()
        async with app.scope():
            async with db.session() as session:
                f1 = _Folder(name="Inbox")
                f2 = _Folder(name="Archive")
                session.add_all([f1, f2])
                await session.flush()
                item = _FolderItem(label="Doc", folder=f1)
                session.add(item)

            # Reassign MANYTOONE relationship -> must audit folder_id diff
            async with db.session() as session:
                loaded_item = await session.get_one(_FolderItem, item.id)
                loaded_f2 = await session.get_one(_Folder, f2.id)
                loaded_item.folder = loaded_f2

            item_history = await audit.for_entity(_FolderItem, item.id)
            assert [e.action for e in item_history] == ["update", "create"]
            assert item_history[0].changes == {"folder_id": {"old": f1.id, "new": f2.id}}

            # Cascade delete parent -> child delete is captured via before_delete
            async with db.session() as session:
                loaded_f2 = await session.get_one(_Folder, f2.id)
                await session.refresh(loaded_f2, ["items"])
                await session.delete(loaded_f2)

            item_history = await audit.for_entity(_FolderItem, item.id)
            assert item_history[0].action == "delete"
            assert item_history[0].changes["label"] == {"old": "Doc", "new": None}

            # Composite primary key
            async with db.session() as session:
                session.add(_CompositeEntry(tenant_code="acme", item_code="sku-1", quantity=5))
            comp_history = await audit.for_entity(_CompositeEntry, "acme:sku-1")
            assert len(comp_history) == 1
            assert comp_history[0].changes["quantity"] == {"old": None, "new": 5}

            # Savepoint rollback reverts inner audit entries while preserving outer ones
            async with db.session() as session:
                outer = _Folder(name="Kept")
                session.add(outer)
                await session.flush()
                with pytest.raises(RuntimeError, match="inner"):
                    async with session.begin_nested():
                        session.add(_Folder(name="RolledBack"))
                        await session.flush()
                        raise RuntimeError("inner")

            folder_entries = await audit.list(entity_type="_Folder", action="create")
            created_names = [e.changes["name"]["new"] for e in folder_entries]
            assert "Kept" in created_names
            assert "RolledBack" not in created_names


async def test_memory_audit_store_handles_naive_and_aware_datetimes() -> None:
    from karu.audit import AuditEntry

    store = MemoryAuditStore()
    aware = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
    naive = datetime(2026, 5, 1, 12, 0, 0)
    await store.write(
        [
            AuditEntry(
                entity_type="Order",
                entity_id="1",
                action="create",
                changes={"total": {"old": None, "new": 10}},
                created_at=aware,
            )
        ]
    )
    found = await store.list(since=naive, until=naive)
    assert len(found) == 1
    assert await store.prune_before(datetime(2026, 5, 2, 0, 0, 0)) == 1
