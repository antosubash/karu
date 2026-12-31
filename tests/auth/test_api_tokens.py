"""API tokens: whom they sign in, what their scopes allow, and when they stop working."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from console_helpers import console_ctx
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, OpenAPIConfig, Options, Routes, orm
from karu.auth import (
    ApiToken,
    ApiTokens,
    ModelUsers,
    RequireTokenScopes,
    SessionGuard,
    api_token,
    create_api_tokens_table,
    current_token,
    token_allows,
    user,
    via,
    with_user,
)
from karu.auth import id as auth_id
from karu.auth.token_commands import TokenListCommand
from karu.config import DatabaseConfig, read_testing_env
from karu.crypt import SecretStr
from karu.db import DB, open_db
from karu.db.errors import DBError
from karu.migrate import Migration
from karu.openapi import generate_openapi
from karu.rate import Throttle
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from karu.web import Request, Response, json_response


class _Base(DeclarativeBase):
    pass


class _Login:
    id: Any

    def auth_id(self) -> int | str:
        return self.id if isinstance(self.id, int) else str(self.id)

    def auth_password(self) -> str:
        return ""

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


class Person(_Login, orm.Model, _Base):
    __tablename__ = "people"
    id: Mapped[int] = mapped_column(primary_key=True, default=None)
    email: Mapped[str]


class Device(_Login, orm.Model, _Base):
    __tablename__ = "devices"
    id: Mapped[UUID] = mapped_column(orm.Uuid, primary_key=True, default_factory=uuid4)
    email: Mapped[str]


def _people(t: Blueprint) -> None:
    t.id()
    t.string("email")


def _devices(t: Blueprint) -> None:
    t.uuid("id").primary()
    t.string("email")


async def _up(schema: Schema) -> None:
    await schema.create("people", _people)
    await create_api_tokens_table(schema, users_table="people")


async def _up_without_users(schema: Schema) -> None:
    await create_api_tokens_table(schema)


async def _me(request: Request) -> Response:
    del request
    token = current_token()
    kind = type(user()).__name__
    return json_response({"id": auth_id(), "kind": kind, "token": token and token.name})


def _routes(router: Router) -> None:
    router.middleware(via(api_token)).group(_token_routes)
    either = via(api_token).or_(lambda request: request.headers.get("x-person") and _ALAN)
    router.middleware(either, RequireTokenScopes("orders:read")).group(
        lambda r: r.get("/either", _me)
    )
    router.middleware(RequireTokenScopes("orders:read")).group(lambda r: r.get("/open", _me))
    router.middleware(via(api_token).optional(), RequireTokenScopes("a")).group(
        lambda r: r.get("/maybe", _me)
    )


def _token_routes(router: Router) -> None:
    router.get("/me", _me)
    router.middleware(RequireTokenScopes("orders:read", "orders:write")).group(
        lambda r: r.get("/orders", _me).name("orders.index")
    )


_ALAN = Person(id=77, email="alan@x.test")


def _options(up: Any = _up, *, users: Any = None) -> Options:
    return Options(
        env=read_testing_env(),
        routes=Routes(bare=_routes),
        users=users,
        migrations=(Migration(name="m1", up=up),),
        openapi=OpenAPIConfig(),
    )


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    options = _options(users=ModelUsers(Person))
    async with TestClient(options) as test_client, test_client.refresh_database():
        test_client.freeze_time()
        yield test_client


def _bearer(plain_text: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plain_text}"}


async def _add[M](db: DB, record: M) -> M:
    async with db.session() as session:
        session.add(record)
    return record


# Over HTTP


async def test_a_token_signs_its_user_in(client: TestClient) -> None:
    ada = await _add(client.app.db, Person(email="ada@x.test"))
    created = await client.app.api_tokens.create("Laptop", user=ada, scopes=["orders:read"])
    res = await client.get("/me", headers=_bearer(created.plain_text))
    res.assert_ok().assert_json({"id": ada.id, "kind": "Person", "token": "Laptop"})

    (await client.get("/me")).assert_unauthorized()
    wrong = await client.get("/me", headers=_bearer(created.plain_text + "x"))
    wrong.assert_unauthorized()
    assert wrong.headers["www-authenticate"] == 'Bearer error="invalid_token"'


async def test_a_token_without_a_user_is_the_user() -> None:
    async with TestClient(_options(_up_without_users)) as client, client.refresh_database():
        created = await client.app.api_tokens.create("Warehouse", scopes=["*"])
        res = await client.get("/orders", headers=_bearer(created.plain_text))
        res.assert_json(
            {"id": f"token:{created.token.id}", "kind": "ApiToken", "token": "Warehouse"}
        )


async def test_require_user_returns_403_for_program_api_token() -> None:
    from karu.auth import require_user

    async def person_only(request: Request) -> Response:
        del request
        person = require_user(Person)
        return json_response({"email": person.email})

    async def token_only(request: Request) -> Response:
        del request
        token = require_user(ApiToken)
        return json_response({"name": token.name})

    def routes(r: Router) -> None:
        r.middleware(via(api_token)).group(
            lambda g: (
                g.get("/person-only", person_only),
                g.get("/token-only", token_only),
            )
        )

    opts = Options(
        env=read_testing_env(),
        routes=Routes(bare=routes),
        users=ModelUsers(Person),
        migrations=(Migration(name="m1", up=_up),),
    )
    async with TestClient(opts) as client, client.refresh_database():
        ada = await _add(client.app.db, Person(email="ada@x.test"))
        user_tok = await client.app.api_tokens.create("User", user=ada, scopes=["*"])
        prog_tok = await client.app.api_tokens.create("Program", scopes=["*"])

        ok_user = await client.get("/person-only", headers=_bearer(user_tok.plain_text))
        ok_user.assert_ok().assert_json({"email": "ada@x.test"})
        ok_token = await client.get("/token-only", headers=_bearer(prog_tok.plain_text))
        ok_token.assert_ok().assert_json({"name": "Program"})
        refused = await client.get("/person-only", headers=_bearer(prog_tok.plain_text))
        refused.assert_forbidden()


async def test_scopes_limit_tokens_but_not_people(client: TestClient) -> None:
    tokens = client.app.api_tokens
    some = await tokens.create("some", scopes=["orders:read"])
    both = await tokens.create("both", scopes=["orders:write", "orders:read", "x"])
    refused = await client.get("/orders", headers=_bearer(some.plain_text))
    refused.assert_forbidden()
    assert refused.headers["www-authenticate"] == (
        'Bearer error="insufficient_scope", scope="orders:read orders:write"'
    )
    (await client.get("/orders", headers=_bearer(both.plain_text))).assert_ok()

    (await client.get("/either", headers=_bearer(some.plain_text))).assert_ok()
    (await client.get("/either", headers={"X-Person": "alan"})).assert_ok()
    (await client.get("/either")).assert_unauthorized()
    (await client.get("/open")).assert_unauthorized()  # no guard signed anyone in


async def test_a_token_stops_when_it_expires_or_is_revoked(client: TestClient) -> None:
    tokens = client.app.api_tokens
    short = await tokens.create("short", scopes=["*"], expires_in=timedelta(hours=1))
    lasting = await tokens.create("lasting", scopes=["*"])
    client.travel(timedelta(minutes=59))
    (await client.get("/me", headers=_bearer(short.plain_text))).assert_ok()
    client.travel(timedelta(minutes=1))
    (await client.get("/me", headers=_bearer(short.plain_text))).assert_unauthorized()

    (await client.get("/me", headers=_bearer(lasting.plain_text))).assert_ok()
    assert await tokens.revoke(lasting.token.id)
    (await client.get("/me", headers=_bearer(lasting.plain_text))).assert_unauthorized()


async def test_the_last_use_is_stored_once_a_minute(client: TestClient) -> None:
    tokens = client.app.api_tokens
    created = await tokens.create("t", scopes=["*"])
    seen = []
    for seconds in (0, 59, 1):
        client.travel(seconds)
        await client.get("/me", headers=_bearer(created.plain_text))
        [token] = await tokens.all()
        seen.append(token.last_used_at)
    assert seen[0] is not None
    assert seen[1] == seen[0]
    assert seen[2] == seen[0] + timedelta(minutes=1)


async def test_a_failure_to_store_the_last_use_does_not_refuse_the_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    created = await client.app.api_tokens.create("t", scopes=["*"])

    async def locked(*args: Any, **kwargs: Any) -> None:
        raise DBError("database is locked")

    monkeypatch.setattr("karu.db.query_write.QueryWriteMixin.update", locked)
    (await client.get("/me", headers=_bearer(created.plain_text))).assert_ok()
    assert "Could not store when API token" in caplog.text


async def test_acting_as_with_scopes_is_a_token(client: TestClient) -> None:
    ada = Person(id=5, email="ada@x.test")
    with client.acting_as(ada):
        (await client.get("/orders")).assert_ok().assert_json(
            {"id": 5, "kind": "Person", "token": None}
        )
    with client.acting_as(ada, scopes=["orders:read"]):
        (await client.get("/me")).assert_ok().assert_json(
            {"id": 5, "kind": "Person", "token": "acting_as"}
        )
        (await client.get("/orders")).assert_forbidden()
    with client.acting_as(ApiToken("ci", "ci", ("orders:read",))):
        (await client.get("/me")).assert_json({"id": "token:ci", "kind": "ApiToken", "token": "ci"})
        (await client.get("/orders")).assert_forbidden()
    (await client.get("/me")).assert_unauthorized()
    with pytest.raises(TypeError, match="needs the user object"):
        client.acting_as(5, scopes=["orders:read"])


async def test_acting_as_with_scopes_wins_over_a_session_fallback() -> None:
    from karu.session import EncryptCookies, StartSession

    users = ModelUsers(Person)

    def routes(router: Router) -> None:
        guard = via(api_token).or_session(SessionGuard(users))
        router.middleware(EncryptCookies(), StartSession(), guard).group(
            lambda r: r.get("/me", _me)
        )

    options = Options(
        env=read_testing_env(),
        routes=Routes(bare=routes),
        users=users,
        migrations=(Migration(name="m1", up=_up),),
    )
    async with TestClient(options) as client, client.refresh_database():
        ada = await _add(client.app.db, Person(email="ada@x.test"))
        with client.acting_as(ada):
            (await client.get("/me")).assert_json({"id": ada.id, "kind": "Person", "token": None})
        with client.acting_as(ada, scopes=["x"]):
            (await client.get("/me")).assert_json(
                {"id": ada.id, "kind": "Person", "token": "acting_as"}
            )


async def test_a_throttle_after_the_guard_counts_by_token() -> None:
    def routes(router: Router) -> None:
        router.middleware(via(api_token), Throttle(1, 60)).group(lambda r: r.get("/me", _me))

    options = Options(
        env=read_testing_env(),
        routes=Routes(bare=routes),
        migrations=(Migration(name="m1", up=_up_without_users),),
    )
    async with TestClient(options) as client, client.refresh_database():
        for name in ("one", "two"):
            created = await client.app.api_tokens.create(name, scopes=["*"])
            (await client.get("/me", headers=_bearer(created.plain_text))).assert_ok()
            (await client.get("/me", headers=_bearer(created.plain_text))).assert_status(429)


async def test_openapi_lists_the_scopes() -> None:
    paths = generate_openapi(App(_options()), OpenAPIConfig())["paths"]
    orders = paths["/orders"]["get"]
    assert orders["security"] == [{"bearerAuth": ["orders:read", "orders:write"]}]
    assert {"401", "403"} <= set(orders["responses"])
    assert paths["/me"]["get"]["security"] == [{"bearerAuth": []}]
    assert paths["/maybe"]["get"]["security"] == [{"bearerAuth": ["a"]}]
    assert "403" not in paths["/me"]["get"]["responses"]


# The store, on both databases


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture
async def db(db_url: str) -> AsyncIterator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await _up(Schema(handle))
        await Schema(handle).create("devices", _devices)
        await create_api_tokens_table(
            Schema(handle), users_table="devices", user_key="uuid", table="device_tokens"
        )
        yield handle
    finally:
        await handle.close()


async def test_only_a_hash_is_stored(db: DB) -> None:
    created = await ApiTokens(db).create("t", scopes=["a", "b", "a"])
    assert created.token.scopes == ("a", "b")
    assert created.plain_text not in repr(created)
    [row] = await db.table("api_tokens").get()
    assert created.plain_text not in str(row)
    found = await ApiTokens(db).find(created.plain_text)
    assert found == created.token
    assert await ApiTokens(db).find("é") is None


async def test_the_tokens_of_one_user(db: DB) -> None:
    tokens = ApiTokens(db, ModelUsers(Person, db=db))
    ada, bob = [await _add(db, Person(email=name)) for name in ("ada", "bob")]
    first = (await tokens.create("first", user=ada, scopes=["*"])).token
    second = (await tokens.create("second", user=ada, scopes=["*"])).token
    other = (await tokens.create("other", user=bob, scopes=["*"])).token
    assert await tokens.all(owner=ada) == [second, first]
    assert len(await tokens.all()) == 3

    assert not await tokens.revoke(other.id, owner=ada)
    assert await tokens.revoke(first.id, owner=ada)
    assert not await tokens.revoke(first.id)
    assert not await tokens.revoke("\0")
    assert await tokens.revoke_all(owner=ada) == 1
    assert await tokens.all() == [other]
    # What is stored by auth.id() must not go to the next token.
    assert await tokens.revoke(other.id)
    assert (await tokens.create("next", scopes=["*"])).token.id not in {
        first.id,
        second.id,
        other.id,
    }
    for call in (tokens.all, tokens.revoke_all):
        with pytest.raises(TypeError, match="owner is None"):
            await call(owner=None)


async def test_an_owner_is_never_taken_for_another_with_the_same_id(db: DB) -> None:
    class Editor(_Login):
        def __init__(self, id: int) -> None:
            self.id = id

    tokens = ApiTokens(db, ModelUsers(Person, db=db))
    ada = await _add(db, Person(email="ada"))
    mine = (await tokens.create("t", user=ada, scopes=["*"])).token
    program = ApiToken(str(ada.id), "program", ("*",))
    assert await tokens.all(owner=program) == []
    assert not await tokens.revoke(mine.id, owner=program)
    assert await tokens.revoke_all(owner=program) == 0
    assert await tokens.all(owner=mine) == [mine]
    phone = await _add(db, Device(email="phone"))
    for wrong in (Editor(ada.id), Editor(404), phone):
        for call in (tokens.all, tokens.revoke_all):
            with pytest.raises(ValueError, match="can't have tokens here"):
                await call(owner=wrong)
    devices = ApiTokens(db, ModelUsers(Device, db=db), table="device_tokens")
    with pytest.raises(ValueError, match="can't have tokens here"):
        await devices.all(owner=ada)
    assert await tokens.all() == [mine]


async def test_a_table_without_users_can_get_them_later(db: DB) -> None:
    schema = Schema(db)
    await create_api_tokens_table(schema, table="later")
    tokens = ApiTokens(db, ModelUsers(Person, db=db), table="later")
    program = (await tokens.create("program", scopes=["*"])).token

    def _owner(t: Blueprint) -> None:
        t.foreign_id("user_id").nullable().index().constrained("people", on_delete="cascade")

    await schema.alter("later", _owner)
    ada = await _add(db, Person(email="ada"))
    mine = (await tokens.create("t", user=ada, scopes=["*"])).token
    assert await tokens.all() == [mine, program]
    assert await tokens.all(owner=ada) == [mine]
    await db.table("people").where("id", ada.id).delete()
    assert await tokens.all() == [program]


async def test_deleting_a_user_deletes_their_tokens(db: DB) -> None:
    tokens = ApiTokens(db, ModelUsers(Person, db=db))
    ada = await _add(db, Person(email="ada"))
    await tokens.create("t", user=ada, scopes=["*"])
    await db.table("people").where("id", ada.id).delete()
    assert await tokens.all() == []


async def test_users_with_uuid_keys(db: DB) -> None:
    tokens = ApiTokens(db, ModelUsers(Device, db=db), table="device_tokens")
    phone = await _add(db, Device(email="phone"))
    created = await tokens.create("t", user=phone, scopes=["*"])
    assert [token.id for token in await tokens.all(owner=phone)] == [created.token.id]
    found = await tokens.find(created.plain_text)
    assert found == created.token
    assert found.user_id == str(phone.id)
    assert await tokens.revoke(created.token.id, owner=phone)


async def test_a_token_needs_a_stored_user_of_the_right_class(db: DB) -> None:
    tokens = ApiTokens(db, ModelUsers(Person, db=db))
    phone = await _add(db, Device(email="phone"))
    for wrong in (Person(id=404, email="x"), phone):
        with pytest.raises(ValueError, match="can't have tokens here"):
            await tokens.create("t", user=wrong, scopes=["*"])
    ada = await _add(db, Person(email="ada"))
    with pytest.raises(ValueError, match="This Person can't have tokens here"):
        await ApiTokens(db).create("t", user=ada, scopes=["*"])


async def test_prune_deletes_only_expired_tokens(db: DB) -> None:
    tokens = ApiTokens(db)
    await tokens.create("lasting", scopes=["*"])
    await tokens.create("later", scopes=["*"], expires_in=timedelta(days=1))
    old = await tokens.create("old", scopes=["*"], expires_in=timedelta(microseconds=1))
    assert await tokens.prune(older_than=timedelta(days=1)) == 0
    assert await tokens.prune() == 1
    assert old.token.name not in [token.name for token in await tokens.all()]


async def test_a_missing_table_says_what_to_do(db: DB) -> None:
    with pytest.raises(DBError, match="create_api_tokens_table"):
        await ApiTokens(db, table="other_tokens").find("x")


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"scopes": "orders"}, TypeError),
        ({"scopes": []}, ValueError),
        ({"scopes": ["two words"]}, ValueError),
        ({"scopes": ['quo"te']}, ValueError),
        ({"scopes": ["*"], "expires_in": timedelta(0)}, ValueError),
        ({"scopes": ["*"], "name": " "}, ValueError),
        ({"scopes": ["*"], "name": "x" * 256}, ValueError),
        ({"scopes": ["*"], "user": None}, TypeError),
    ],
)
async def test_wrong_arguments_are_refused(
    db: DB, arguments: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        call: dict[str, Any] = {"name": "t", **arguments}
        await ApiTokens(db).create(**call)
    assert await ApiTokens(db).all() == []


async def test_scopes_follow_whoever_is_signed_in(client: TestClient) -> None:
    assert current_token() is None
    assert not token_allows("a")
    created = await client.app.api_tokens.create("t", scopes=["a"])
    with with_user(created.token):  # as a guard of the app's own that calls find() does
        assert current_token() == created.token
        assert token_allows("a") and not token_allows("b")
        with with_user(None):
            assert current_token() is None
            assert not token_allows("a")
    with with_user(_ALAN):
        assert token_allows("b")


# Commands


async def test_commands_manage_tokens(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    ada = await _add(client.app.db, Person(email="ada@x.test"))
    console = client.command()
    created = await console.run(
        "token:create", "Laptop", "--scope=orders:read", "--scope=x", f"--user={ada.id}", "--days=9"
    )
    assert created.exit_code == 0, created.output
    plain_text = created.output.split()[-1]
    (await client.get("/me", headers=_bearer(plain_text))).assert_ok()

    listed = (await console.run("token:list")).output
    assert "Laptop" in listed
    assert plain_text not in listed

    [token] = await client.app.api_tokens.all()
    assert token.expires_at is not None and token.user_id == ada.id
    narrow, printed = console_ctx(client.app, width=80, command=TokenListCommand())
    await TokenListCommand().handle(narrow)
    assert token.id in printed.getvalue()  # whole, to copy it into token:revoke
    assert (await console.run("token:revoke", token.id)).exit_code == 0
    assert (await console.run("token:revoke", token.id)).exit_code == 1
    assert "No API tokens" in (await console.run("token:list")).output
    assert "Deleted 0" in (await console.run("token:prune", "--days=1")).output
    assert (await console.run("token:create", "t", "--scope=*", "--user=404")).exit_code == 1
    assert (await console.run("token:create", "t", "--scope=a b")).exit_code == 1
    assert (await console.run("token:create", "t")).exit_code == 2


async def test_authenticate_joins_model_user_in_single_query(client: TestClient) -> None:
    ada = await _add(client.app.db, Person(email="ada@join.test"))
    created = await client.app.api_tokens.create("joined", user=ada, scopes=["*"])

    # Warm up once so last_used_at is recorded within the 1-minute debounce window.
    first = await client.get("/me", headers=_bearer(created.plain_text))
    first.assert_ok().assert_json({"id": ada.id, "kind": "Person", "token": "joined"})

    queries: list[str] = []
    client.app.db.on_query(lambda event: queries.append(event.sql))

    second = await client.get("/me", headers=_bearer(created.plain_text))
    second.assert_ok().assert_json({"id": ada.id, "kind": "Person", "token": "joined"})
    assert len(queries) == 1
    assert "JOIN" in queries[0].upper()


async def test_joined_authenticated_user_is_detached_and_updatable(db: DB) -> None:
    import sqlalchemy as sa

    tokens = ApiTokens(db, ModelUsers(Person, db=db))
    ada = await _add(db, Person(email="ada@detached.test"))
    created = await tokens.create("laptop", user=ada, scopes=["*"])

    class _Req:
        def bearer_token(self) -> str:
            return created.plain_text

    req: Any = _Req()
    principal = await tokens.authenticate(req)
    assert isinstance(principal, Person)
    state = sa.inspect(principal)
    assert state.detached is True
    assert state.transient is False
    assert state.key is not None

    principal.email = "ada-updated@detached.test"
    async with db.session() as session:
        session.add(principal)
    reloaded = await ModelUsers(Person, db=db).find_by_id(ada.id)
    assert reloaded is not None and reloaded.email == "ada-updated@detached.test"


async def test_single_table_spec_rejects_sti_leaf_subclass() -> None:
    from sqlalchemy.orm import DeclarativeBase, MappedAsDataclass, mapped_column

    from karu.orm._records import single_table_spec

    class _Base(MappedAsDataclass, DeclarativeBase):
        pass

    class _Account(_Base):
        __tablename__ = "sti_accounts"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        kind: Mapped[str]
        __mapper_args__ = {  # noqa: RUF012
            "polymorphic_on": "kind",
            "polymorphic_identity": "base",
        }

    class _AdminAccount(_Account):
        __mapper_args__ = {"polymorphic_identity": "admin"}  # noqa: RUF012

    assert single_table_spec(_Account) is None
    assert single_table_spec(_AdminAccount) is None


async def test_program_only_table_fallback_inside_transaction(db: DB) -> None:
    await create_api_tokens_table(Schema(db), table="program_only_tokens")
    tokens = ApiTokens(db, ModelUsers(Person, db=db), table="program_only_tokens")
    created = await tokens.create("svc", scopes=["*"])

    class _Req:
        def bearer_token(self) -> str:
            return created.plain_text

    async with db.transaction():
        req: Any = _Req()
        principal = await tokens.authenticate(req)
        assert principal == created.token
