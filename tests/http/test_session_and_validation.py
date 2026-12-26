"""Tests for Phase 3 Slice 3-2: karu.session, security middleware, karu.validation, Precognition."""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, ClassVar

import pytest
from pydantic import MISSING, BaseModel, Field, TypeAdapter
from starlette.datastructures import UploadFile

from karu._internal.clock import FrozenClock
from karu._internal.errors import ForbiddenError
from karu._internal.json import SecretStr
from karu.app import App
from karu.config.env import read_testing_env
from karu.config.models import Config, DatabaseConfig, HashingConfig, SessionConfig
from karu.cookie import Cookie
from karu.crypt import Encrypter, Hidden, generate_key
from karu.db import open_db
from karu.hash import Hasher, PasswordRule
from karu.middleware.base import MiddlewareStack, MiddlewareStacks
from karu.middleware.input import ConvertEmptyStrings, TrimStrings
from karu.options import Options, Routes
from karu.routing.router import Router
from karu.schema import Blueprint, Schema
from karu.session import (
    MAX_COOKIE_HEADER_BYTES,
    CookieSessionStore,
    DatabaseSessionStore,
    EncryptCookies,
    FileSessionStore,
    MemorySessionStore,
    RedisSessionStore,
    Session,
    SessionTooLargeError,
    StartSession,
    ValidateCSRFToken,
    create_sessions_table,
    generate_session_id,
    is_valid_session_id,
)
from karu.testing import TestClient, TestResponse, fake_file, fake_image
from karu.testing.services import require_postgres, require_redis
from karu.validation import (
    Confirmed,
    Contains,
    CurrentPassword,
    Custom,
    Distinct,
    Exists,
    FileRule,
    HandlePrecognition,
    ImageRule,
    In,
    MaxLen,
    MinLen,
    NotIn,
    Password,
    PrecognitionShortCircuit,
    RequiredIf,
    RequiredWithout,
    Unique,
    ValidationContext,
    ValidationError,
    can_use_raw_json_fast_path,
    field,
    scrub_old_input,
    sniff_mime,
    validate,
)
from karu.web.kernel import Kernel
from karu.web.request import Request
from karu.web.response import Response, json_response
from karu.web.response import text as text_response


class _FakeApp:
    """Minimal app double providing encrypter, config, db, and hasher."""

    def __init__(
        self,
        *,
        encrypter: Encrypter | None = None,
        config: Config | None = None,
        db: Any = None,
        hasher: Hasher | None = None,
    ) -> None:
        self.encrypter = encrypter
        self.config = config or Config()
        self.db = db
        self.hasher = hasher
        self.clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))


def _asgi_app(
    router: Router,
    *,
    web_mw: list[Any] | None = None,
    api_mw: list[Any] | None = None,
    global_mw: list[Any] | None = None,
    encrypter: Encrypter | None = None,
    session_cfg: SessionConfig | None = None,
    db: Any = None,
    hasher: Hasher | None = None,
) -> Kernel:
    cfg = Config(session=session_cfg or SessionConfig(secure=False))
    stacks = MiddlewareStacks(
        global_=MiddlewareStack(global_mw or ()),
        web=MiddlewareStack(web_mw or ()),
        api=MiddlewareStack(api_mw or ()),
    )
    return Kernel(
        _FakeApp(encrypter=encrypter, config=cfg, db=db, hasher=hasher),
        router.compile(),
        stacks,
    )


async def _httpx_client(asgi_app: Any) -> Any:
    import httpx2

    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=asgi_app),
        base_url="http://localhost",
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# 1. Session unit tests
# ---------------------------------------------------------------------------


def test_session_id_validation() -> None:
    sid = generate_session_id()
    assert is_valid_session_id(sid)
    assert not is_valid_session_id("short")
    assert not is_valid_session_id("../etc/passwd" + "a" * 30)
    assert not is_valid_session_id("a" * 129)
    assert not is_valid_session_id("a" * 32 + "!")


def test_session_values_are_read_and_changed_by_key() -> None:
    sess = Session("a" * 32)
    assert not sess.is_dirty
    assert "cart" not in sess
    with pytest.raises(KeyError):
        sess["cart"]
    with pytest.raises(KeyError):
        del sess["cart"]
    assert not sess.is_dirty
    assert sess  # also when empty: `if request.session:` asks whether there is one

    sess["cart"] = [7]
    assert sess.is_dirty
    assert "cart" in sess
    assert sess["cart"] == sess.get("cart") == [7]
    assert list(sess) == ["cart"]

    sess.mark_clean()
    del sess["cart"]
    assert sess.is_dirty
    assert not sess.has("cart")


async def test_a_value_set_by_key_is_there_on_the_next_request() -> None:
    async def add(request: Request) -> Response:
        request.session["cart"] = [*request.session.get("cart", []), 7]
        return json_response(request.session["cart"])

    def routes(router: Router) -> None:
        router.middleware(EncryptCookies(), StartSession()).get("/add", add)

    async with TestClient(Options(env=read_testing_env({}), routes=Routes(web=routes))) as client:
        await client.get("/add")
        assert (await client.get("/add")).json() == [7, 7]


def test_session_api_flash_errors_and_lifecycle() -> None:
    sess = Session()
    assert is_valid_session_id(sess.id)
    assert sess.is_dirty

    sess.put("name", "Alice")
    assert sess.get("name") == "Alice"
    assert sess.value_or("missing", "fallback") == "fallback"
    assert sess.has("name")
    assert sess.pull("name") == "Alice"
    assert not sess.has("name")
    sess.put("temp", 1)
    sess.forget("temp")
    assert not sess.has("temp")

    sess.user_id = 42
    assert sess.user_id == 42
    sess.set_previous_url("http://localhost/form")
    assert sess.previous_url() == "http://localhost/form"

    # Flash lifecycle: flash -> survives 1 age_flash_data -> removed on 2nd
    sess.flash("notice", "Saved!")
    sess.flash_now("instant", "Now!")
    sess.flash_errors({"email": ["bad"]}, bag="signup")
    sess.flash_input({"email": "x@y"})
    assert sess.get("instant") == "Now!"
    assert sess.errors("signup") == {"email": ["bad"]}
    assert sess.old("email") == "x@y"

    sess.age_flash_data()
    assert sess.get("instant") is None
    assert sess.get("notice") == "Saved!"
    assert sess.errors("signup") == {"email": ["bad"]}
    assert sess.old("email") == "x@y"

    sess.keep("notice")
    sess.age_flash_data()
    assert sess.get("notice") == "Saved!"
    assert sess.errors("signup") == {}
    assert sess.old("email") is None

    sess.reflash()
    sess.age_flash_data()
    assert sess.get("notice") == "Saved!"
    sess.age_flash_data()
    assert sess.get("notice") is None

    # Regenerate / invalidate
    old_id = sess.id
    old_tok = sess.token()
    new_id = sess.regenerate(destroy_old=True)
    assert new_id != old_id
    assert old_id in sess.old_ids
    assert sess.token() != old_tok

    inv_id = sess.invalidate()
    assert inv_id != new_id
    assert sess.user_id is None
    assert sess.token() != old_tok


# ---------------------------------------------------------------------------
# 2. Session store contract tests (Memory, File, SQLite, PG17, Redis, Cookie)
# ---------------------------------------------------------------------------


async def _exercise_session_store(store: Any, clock: FrozenClock) -> None:
    sid1 = generate_session_id()
    sid2 = generate_session_id()
    sid3 = generate_session_id()
    assert await store.read(sid1) is None

    await store.write(sid1, {"k": "v", "list": [1, 2]}, 60, user_id=7)
    await store.write(sid2, {"k": "v2"}, 60, user_id=7)
    await store.write(sid3, {"k": "other"}, 600, user_id=9)
    assert await store.read(sid1) == {"k": "v", "list": [1, 2]}

    assert await store.destroy(sid1) is True
    assert await store.read(sid1) is None
    assert await store.destroy(sid1) is False

    # Per-user invalidation when supported
    if hasattr(store, "invalidate_user_sessions"):
        await store.write(sid1, {"k": "v1"}, 60, user_id=7)
        removed = await store.invalidate_user_sessions(7)
        assert removed == 2
        assert await store.read(sid1) is None
        assert await store.read(sid2) is None
        assert await store.read(sid3) == {"k": "other"}

    # Expiration + GC
    clock.travel(timedelta(seconds=120))
    await store.write(sid1, {"short": True}, 10, user_id=1)
    clock.travel(timedelta(seconds=20))
    assert await store.read(sid1) is None
    await store.gc()
    await store.destroy(sid3)


async def test_memory_and_file_session_stores(tmp_path: Path) -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    await _exercise_session_store(MemorySessionStore(clock=clock), clock)

    file_dir = tmp_path / "sessions"
    file_store = FileSessionStore(file_dir, clock=clock)
    await _exercise_session_store(file_store, clock)

    # Strict session ID & symlink O_NOFOLLOW protection
    assert await file_store.read("../evil" + "a" * 30) is None
    with pytest.raises(ValueError, match="Invalid session ID"):
        await file_store.write("../evil" + "a" * 30, {}, 60)

    target = tmp_path / "secret.json"
    target.write_text('{"d":{"stolen":true},"e":9999999999}', encoding="utf-8")
    link_sid = generate_session_id()
    (file_dir / f"{link_sid}.json").symlink_to(target)
    assert await file_store.read(link_sid) is None


async def test_database_session_store_sqlite() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await create_sessions_table(schema)
        store = DatabaseSessionStore(db, clock=clock)
        await _exercise_session_store(store, clock)
    finally:
        await db.close()


@pytest.mark.integration
async def test_database_session_store_pg17() -> None:
    import sqlalchemy as sa

    base_pg_url = require_postgres()
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(base_pg_url)))
    try:
        async with admin_db.primary_engine.begin() as conn:
            await conn.execute(sa.text(f'CREATE SCHEMA "{schema_name}"'))
        try:
            pg_url = f"{base_pg_url}?options=-csearch_path%3D{schema_name}"
            db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
            try:
                await create_sessions_table(Schema(db))
                store = DatabaseSessionStore(db, clock=clock)
                await _exercise_session_store(store, clock)
            finally:
                await db.close()
        finally:
            async with admin_db.primary_engine.begin() as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
    finally:
        await admin_db.close()


@pytest.mark.integration
async def test_redis_session_store_live() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(require_redis())
    prefix = f"karu_t_{uuid.uuid4().hex[:12]}:"
    try:
        store = RedisSessionStore(client, prefix=prefix)
        sid1 = generate_session_id()
        sid2 = generate_session_id()
        await store.write(sid1, {"role": "admin"}, 60, user_id=99)
        await store.write(sid2, {"role": "editor"}, 60, user_id=99)
        assert await store.read(sid1) == {"role": "admin"}
        removed = await store.invalidate_user_sessions(99)
        assert removed == 2
        assert await store.read(sid1) is None
        assert await store.read(sid2) is None
    finally:
        keys = [k async for k in client.scan_iter(match=f"{prefix}*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


async def test_cookie_session_store_encryption_and_4096_cap() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    enc = Encrypter(generate_key())
    store = CookieSessionStore(enc, "karu_session", clock=clock)
    sid = generate_session_id()

    cookie = store.encode_cookie(sid, {"hello": "world"}, 60, secure=True)
    decoded = store.decode_cookie(cookie.value)
    assert decoded == (sid, {"hello": "world"})

    # Reject forged plaintext JSON when not decrypted by EncryptCookies
    forged = f'{{"id":"{sid}","d":{{"admin":true}},"e":9999999999}}'
    assert store.decode_cookie(forged, already_decrypted=False) is None
    assert store.decode_cookie(forged, already_decrypted=True) == (sid, {"admin": True})

    # Tampered ciphertext rejected
    tampered = cookie.value[:-4] + ("AAAA" if cookie.value[-4:] != "AAAA" else "BBBB")
    assert store.decode_cookie(tampered) is None

    # Expired cookie rejected
    clock.travel(timedelta(seconds=120))
    assert store.decode_cookie(cookie.value) is None

    # Final encrypted Set-Cookie header > 4096 bytes raises SessionTooLargeError
    big_data = {"blob": "x" * 3200}
    with pytest.raises(SessionTooLargeError):
        await store.write(sid, big_data, 60)

    # Confirm exact boundary: header length <= 4096 passes, > 4096 fails
    ok_cookie = store.encode_cookie(sid, {"blob": "x" * 2000}, 60, secure=True)
    assert len(ok_cookie.to_header_value().encode("utf-8")) <= MAX_COOKIE_HEADER_BYTES


# ---------------------------------------------------------------------------
# 3. Middleware tests: EncryptCookies, StartSession, ValidateCSRFToken
# ---------------------------------------------------------------------------


async def test_encrypt_cookies_tamper_aad_and_except() -> None:
    enc = Encrypter(generate_key())
    router = Router()

    async def read_set(request: Any) -> Any:
        return (
            json_response({"cookies": request.cookies})
            .with_cookie(Cookie("secret_c", "alpha", secure=False))
            .with_cookie(Cookie("plain_c", "beta", secure=False))
        )

    router.get("/cookies", read_set)
    kernel = _asgi_app(
        router,
        web_mw=[EncryptCookies(except_=("plain_*",), encrypter=enc)],
        encrypter=enc,
    )
    async with await _httpx_client(kernel) as client:
        r1 = await client.get("/cookies")
        assert r1.status_code == 200
        secret_hdr = r1.cookies["secret_c"]
        assert secret_hdr.startswith("v1.")
        assert r1.cookies["plain_c"] == "beta"

        # Valid round-trip
        r2 = await client.get("/cookies")
        assert r2.json()["cookies"] == {"secret_c": "alpha", "plain_c": "beta"}

        # AAD swap: copy secret_c ciphertext under another cookie name -> dropped!
        r3 = await client.get(
            "/cookies",
            headers={"Cookie": f"other_c={secret_hdr}; secret_c=tampered; plain_c=beta"},
        )
        assert r3.json()["cookies"] == {"plain_c": "beta"}

    # No encrypter configured -> fails closed (500 from kernel) instead of passing cookies through
    no_enc_kernel = _asgi_app(router, web_mw=[EncryptCookies()])
    async with await _httpx_client(no_enc_kernel) as client:
        r4 = await client.get("/cookies", headers={"Cookie": "raw=123"})
        assert r4.status_code == 500


async def test_start_session_cookie_store_and_csrf_middleware() -> None:
    enc = Encrypter(generate_key())
    store = CookieSessionStore(enc, "karu_session")
    router = Router()

    async def form_get(request: Any) -> Any:
        return json_response(
            {"token": request.session.token(), "count": request.session.get("count", 0)}
        )

    async def form_post(request: Any) -> Any:
        request.session.put("count", request.session.get("count", 0) + 1)
        return json_response({"ok": True, "count": request.session.get("count")})

    router.get("/form", form_get)
    router.post("/submit", form_post)
    router.post("/webhooks/stripe", form_post)

    kernel = _asgi_app(
        router,
        web_mw=[
            EncryptCookies(encrypter=enc),
            StartSession(store, lottery=(0, 100)),
            ValidateCSRFToken(except_=("webhooks/*",)),
        ],
        encrypter=enc,
        session_cfg=SessionConfig(secure=False, http_only=True, same_site="lax"),
    )
    async with await _httpx_client(kernel) as client:
        g = await client.get("/form")
        assert g.status_code == 200
        tok = g.json()["token"]

        # Forged plaintext JSON session cookie is dropped by EncryptCookies (in separate client)!
        forged = f'{{"id":"{generate_session_id()}","d":{{"count":999}},"e":9999999999}}'
        async with await _httpx_client(kernel) as forged_client:
            g_forged = await forged_client.get(
                "/form", headers={"Cookie": f"karu_session={forged}"}
            )
            assert g_forged.json()["count"] == 0

        # Missing CSRF token -> 419 + X-CSRF-Error: token-mismatch
        bad = await client.post("/submit", json={"hello": "world"})
        assert bad.status_code == 419
        assert bad.headers.get("X-CSRF-Error") == "token-mismatch"

        # Wrong CSRF token -> 419
        bad2 = await client.post("/submit", headers={"X-CSRF-TOKEN": "wrong"})
        assert bad2.status_code == 419
        assert bad2.headers.get("X-CSRF-Error") == "token-mismatch"

        # Valid CSRF token via X-CSRF-TOKEN header
        ok = await client.post("/submit", headers={"X-CSRF-TOKEN": tok})
        assert ok.status_code == 200
        assert ok.json() == {"ok": True, "count": 1}

        # Valid CSRF token via JSON _token field
        ok2 = await client.post("/submit", json={"_token": tok})
        assert ok2.status_code == 200
        assert ok2.json() == {"ok": True, "count": 2}

        # Valid CSRF token via X-XSRF-TOKEN header
        ok3 = await client.post("/submit", headers={"X-XSRF-TOKEN": tok})
        assert ok3.status_code == 200
        assert ok3.json() == {"ok": True, "count": 3}

        # Wildcard except_ skips CSRF
        hook = await client.post("/webhooks/stripe")
        assert hook.status_code == 200


async def test_csrf_check_does_not_run_input_transforms_on_json_body() -> None:
    from karu.middleware.base import middleware_func

    enc = Encrypter(generate_key())
    store = CookieSessionStore(enc, "karu_session")
    seen: list[str] = []

    async def record_transform(request: Any, call_next: Any) -> Any:
        request.transform(lambda path, value: (seen.append(path), value)[1])
        return await call_next(request)

    async def ok(request: Any) -> Any:
        return json_response({"ok": True})

    router = Router()
    router.post("/submit", ok)
    kernel = _asgi_app(
        router,
        web_mw=[
            EncryptCookies(encrypter=enc),
            StartSession(store, lottery=(0, 100)),
            middleware_func(record_transform),
            ValidateCSRFToken(),
        ],
        encrypter=enc,
        session_cfg=SessionConfig(secure=False, http_only=True, same_site="lax"),
    )
    async with await _httpx_client(kernel) as client:
        await client.get("/submit")  # prime the session cookie jar
        bad = await client.post("/submit", json={"_token": "wrong", "pad": ["a", "b", "c"]})
        assert bad.status_code == 419
        assert seen == []


# ---------------------------------------------------------------------------
# 4. Validation: MISSING, raw JSON fast path, authorize(), Phase 2 skip
# ---------------------------------------------------------------------------


class _PatchPayload(BaseModel):
    name: str | MISSING = MISSING
    nickname: str | MISSING | None = MISSING


async def test_missing_omitted_vs_null() -> None:
    omitted = await validate(_PatchPayload, {})
    assert omitted.name is MISSING
    assert omitted.nickname is MISSING

    explicit_null = await validate(_PatchPayload, {"nickname": None})
    assert explicit_null.name is MISSING
    assert explicit_null.nickname is None

    with pytest.raises(ValidationError) as exc_info:
        await validate(_PatchPayload, {"name": None})
    assert set(exc_info.value.errors) == {"name"}


async def test_raw_json_fast_path(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Item(BaseModel):
        email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
        qty: int

    calls = 0
    orig = TypeAdapter.validate_json

    def _spy(self: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return orig(self, data, *args, **kwargs)

    monkeypatch.setattr(TypeAdapter, "validate_json", _spy)

    router = Router()

    async def create(request: Any) -> Any:
        item = await request.validate(_Item)
        return json_response({"email": str(item.email), "qty": item.qty})

    router.post("/items", create)
    kernel = _asgi_app(router, web_mw=[TrimStrings(), ConvertEmptyStrings()])
    async with await _httpx_client(kernel) as client:
        r = await client.post("/items", json={"email": "alice@example.com", "qty": 3})
        assert r.status_code == 200
        assert calls == 1

    # Helper checks
    class _ReqStub:
        def __init__(self, transforms: list[Any]) -> None:
            self._transforms = transforms

    trim = TrimStrings()
    trim_except = TrimStrings(except_=["bio"])
    assert can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a":"hello"}')
    assert can_use_raw_json_fast_path(
        _ReqStub([trim._transform]), b'{"name": "first", "tags": ["a", "b"]}'
    )
    assert can_use_raw_json_fast_path(
        _ReqStub([trim._transform]), b'{\n  "name": "hello world",\n  "quote": "x\\""\n}'
    )
    assert can_use_raw_json_fast_path(_ReqStub([trim_except._transform]), b'{"bio": "clean"}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim_except._transform]), b'{"bio": " raw "}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a":" hello "}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a": " hello"}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a": "hello "}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a":""}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a": "hi\\n"}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a": "\xc2\xa0hi"}')
    assert not can_use_raw_json_fast_path(_ReqStub([trim._transform]), b'{"a": "unclosed')
    assert not can_use_raw_json_fast_path(_ReqStub([lambda _p, v: v]), b'{"a":"hello"}')


async def test_authorize_fail_closed_and_403() -> None:
    class _NoneAuth(BaseModel):
        x: int

        @classmethod
        def authorize(cls, _r: Any) -> Any:
            return None

    class _DenyAuth(BaseModel):
        x: int

        @classmethod
        async def authorize(cls, _r: Any) -> bool:
            return False

    router = Router()
    router.post("/none", lambda request: _val(request, _NoneAuth))
    router.post("/deny", lambda request: _val(request, _DenyAuth))

    async def _val(request: Any, cls: type[Any]) -> Any:
        await request.validate(cls)
        return json_response({"ok": True})

    kernel = _asgi_app(router)
    async with await _httpx_client(kernel) as client:
        r_deny = await client.post("/deny", json={"x": 1}, headers={"Accept": "application/json"})
        assert r_deny.status_code == 403

    with pytest.raises(TypeError, match="returned None"):
        await _val_direct(_NoneAuth)
    with pytest.raises(ForbiddenError):
        await _val_direct(_DenyAuth)


async def _val_direct(cls: type[Any]) -> None:
    from karu.validation.validator import validate_request

    class _MinimalReq:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}
            self.query_params: dict[str, str] = {}

    await validate_request(_MinimalReq(), cls)


async def test_db_rules_and_skip_on_failed_fields_and_nested_items() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)

        def _users(bp: Blueprint) -> None:
            bp.id()
            bp.string("email").unique()
            bp.string("role")

        await schema.create("users", _users)
        await db.table("users").insert({"email": "taken@example.com", "role": "admin"})

        seen_codes: list[str] = []
        seen_emails: list[str] = []

        class _LineItem(BaseModel):
            code: str = Field(min_length=3)
            qty: int = Field(gt=0)

        class _Order(BaseModel):
            email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
            role: str
            items: list[_LineItem]

            @classmethod
            def messages(cls) -> dict[str, str]:
                return {"role": "Custom message for :attribute."}

            @classmethod
            def labels(cls) -> dict[str, str]:
                return {"role": "user role"}

        async def _track_code(val: str, ctx: ValidationContext) -> str | None:
            seen_codes.append(ctx.field_path)
            return "bad code" if val == "BAD" else None

        async def _track_email(val: str, ctx: ValidationContext) -> str | None:
            seen_emails.append(ctx.field_path)
            return await Unique("users", "email").check(val, ctx)

        # email fails Phase 1 -> Unique MUST be skipped
        # items.0.code fails Phase 1 -> items.0.code skipped, items.1.code STILL checked!
        with pytest.raises(ValidationError) as exc_info:
            await validate(
                _Order,
                {
                    "email": "not-an-email",
                    "role": "guest",
                    "items": [
                        {"code": "x", "qty": 1},
                        {"code": "BAD", "qty": 2},
                    ],
                },
                field("email", _track_email),
                field("role", Exists("users", "role")),
                field("items.*.code", _track_code),
                db=db,
            )
        errs = exc_info.value.errors
        assert "email" in errs
        assert seen_emails == []
        assert seen_codes == ["items.1.code"]
        assert "items.1.code" in errs
        assert "role" in errs

        # Valid email that already exists fails Unique; ignore lets self pass
        with pytest.raises(ValidationError) as exc2:
            await validate(
                _Order,
                {
                    "email": "taken@example.com",
                    "role": "admin",
                    "items": [{"code": "OK1", "qty": 1}],
                },
                field("email", Unique("users", "email")),
                field("role", Exists("users", "role")),
                db=db,
            )
        assert "email" in exc2.value.errors

        ok = await validate(
            _Order,
            {
                "email": "taken@example.com",
                "role": "admin",
                "items": [{"code": "OK1", "qty": 1}],
            },
            field("email", Unique("users", "email", ignore=1)),
            field("role", Exists("users", "role")),
            db=db,
        )
        assert ok.email == "taken@example.com"
    finally:
        await db.close()


async def test_builtin_rules_password_current_password_and_file_magic() -> None:
    hasher = Hasher(HashingConfig(time_cost=1, memory_cost=8192, parallelism=1))
    try:
        pw_hash = await hasher.make("Secret123!")

        class _ChangePw(BaseModel):
            current_password: str
            password: str
            password_confirmation: str
            tags: list[str]
            plan: str
            flag: bool = False
            note: str = ""
            backup: str = ""
            website: str = ""

        pw_rule = PasswordRule().min(8).mixed_case().numbers().symbols()
        with pytest.raises(ValidationError) as exc_info:
            await validate(
                _ChangePw,
                {
                    "current_password": "wrong",
                    "password": "weak",
                    "password_confirmation": "diff",
                    "tags": ["a", "a"],
                    "plan": "banned",
                    "flag": True,
                    "note": "",
                    "backup": "",
                    "website": "http://example.com",
                },
                field("current_password", CurrentPassword()),
                field("password", Password(pw_rule), Confirmed()),
                field("tags", Distinct(), MaxLen(1)),
                field("plan", In(["free", "pro"]), NotIn(["banned"])),
                field("note", RequiredIf("flag", True)),
                field("backup", RequiredWithout("note")),
                field("website", Contains("https://"), MinLen(30)),
                field("plan", Custom(lambda v: "nope" if v == "banned" else None)),
                hasher=hasher,
                user={"password": pw_hash},
            )
        errs = exc_info.value.errors
        for k in ("current_password", "password", "tags", "plan", "note", "backup", "website"):
            assert k in errs
    finally:
        hasher.close()

    # FileRule & ImageRule magic-byte spoofing rejection
    evil_png = UploadFile(file=io.BytesIO(b"not a real png!"), filename="evil.png")
    _, good_png_bytes, _ = fake_image("good.png")
    good_png = UploadFile(file=io.BytesIO(good_png_bytes), filename="good.png")
    assert sniff_mime(good_png_bytes) == "image/png"
    assert sniff_mime(b"not a real png!") is None
    assert fake_file("doc.pdf", b"%PDF-1.4")[0] == "doc.pdf"

    class _Upload(BaseModel):
        model_config = {"arbitrary_types_allowed": True}
        avatar: UploadFile

    with pytest.raises(ValidationError) as file_exc:
        await validate(_Upload, {"avatar": evil_png}, field("avatar", ImageRule()))
    assert "avatar" in file_exc.value.errors

    valid_up = await validate(
        _Upload, {"avatar": good_png}, field("avatar", ImageRule(max_bytes=4096))
    )
    assert valid_up.avatar.filename == "good.png"

    pdf_file = UploadFile(file=io.BytesIO(b"%PDF-1.4\nhello"), filename="doc.pdf")
    valid_pdf = await validate(
        _Upload,
        {"avatar": pdf_file},
        field("avatar", FileRule(max_bytes=1024, mimes=("application/pdf",), extensions=("pdf",))),
    )
    assert valid_pdf.avatar.filename == "doc.pdf"


# ---------------------------------------------------------------------------
# 5. Browser redirect-back old-input scrubbing & error bags
# ---------------------------------------------------------------------------


async def test_browser_validation_redirect_scrubs_secrets_and_flashes_bag() -> None:
    @dataclass
    class _RegisterForm:
        dont_flash: ClassVar[tuple[str, ...]] = ("card_cvv",)
        name: str
        email: Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
        password: str
        password_confirmation: str
        current_password: str
        api_key: SecretStr
        pin: Annotated[str, Hidden]
        card_cvv: str

    scrubbed = scrub_old_input(
        {
            "name": "Alice",
            "email": "alice@example.com",
            "password": "secret",
            "password_confirmation": "secret",
            "current_password": "old",
            "new_password": "new",
            "new_password_confirmation": "new",
            "api_key": "sk-123",
            "pin": "9999",
            "card_cvv": "123",
        },
        model_cls=_RegisterForm,
    )
    assert scrubbed == {"name": "Alice", "email": "alice@example.com"}

    store = MemorySessionStore()
    router = Router()

    async def submit(request: Any) -> Any:
        await request.validate(_RegisterForm, bag="register")
        return text_response("created")

    async def show_form(request: Any) -> Any:
        return json_response(
            {
                "errors": request.errors("register"),
                "old_name": request.old("name"),
                "old_password": request.old("password"),
                "old_cvv": request.old("card_cvv"),
            }
        )

    router.post("/register", submit)
    router.get("/register", show_form)

    kernel = _asgi_app(router, web_mw=[StartSession(store, lottery=(0, 100))])
    async with await _httpx_client(kernel) as client:
        r = await client.post(
            "/register",
            data={
                "name": "Alice",
                "email": "bad-email",
                "password": "secret",
                "password_confirmation": "secret",
                "current_password": "old",
                "api_key": "sk-123",
                "pin": "9999",
                "card_cvv": "123",
            },
            headers={"Referer": "http://localhost/register", "Accept": "text/html"},
        )
        assert r.status_code == 303
        assert r.headers["location"] == "http://localhost/register"

        form_page = await client.get("/register")
        body = form_page.json()
        assert "email" in body["errors"]
        assert body["old_name"] == "Alice"
        assert body["old_password"] is None
        assert body["old_cvv"] is None

        # API client gets 422 JSON directly
        api_r = await client.post(
            "/register",
            json={
                "name": "Alice",
                "email": "bad",
                "password": "s",
                "password_confirmation": "s",
                "current_password": "o",
                "api_key": "k",
                "pin": "1",
                "card_cvv": "2",
            },
            headers={"Accept": "application/json"},
        )
        TestResponse(api_r).assert_validation_errors(["email"])


# ---------------------------------------------------------------------------
# 6. Precognition end-to-end tests + TestClient helpers
# ---------------------------------------------------------------------------


async def test_precognition_short_circuit_and_validate_only() -> None:
    side_effects: list[str] = []
    async_checks: list[str] = []

    class _Signup(BaseModel):
        name: str = Field(min_length=2)
        email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    async def signup(request: Any) -> Any:
        data = await request.validate(
            _Signup,
            field(
                "email",
                Custom(lambda _v, ctx: (async_checks.append(ctx.field_path), None)[1]),
            ),
        )
        side_effects.append(str(data.email))
        return json_response({"created": str(data.email)}, status=201)

    def _register_routes(r: Router) -> None:
        r.post("/signup", signup).precognitive().middleware(HandlePrecognition())

    app = App(Options(routes=Routes(web=_register_routes)))
    async with TestClient(app) as client:
        # Valid Precognition -> 204 + Precognition-Success: true; handler side effect NEVER runs!
        ok_p = await client.with_precognition().post(
            "/signup", json={"name": "Alice", "email": "alice@example.com"}
        )
        ok_p.assert_successful_precognition()
        assert side_effects == []

        # Invalid Precognition filtered to Precognition-Validate-Only: name
        async_checks.clear()
        only_name_bad = await client.with_precognition("name").post(
            "/signup", json={"name": "A", "email": "bad-email"}
        )
        only_name_bad.assert_header("Precognition", "true")
        only_name_bad.assert_validation_errors(["name"])
        assert "email" not in only_name_bad.json()["errors"]
        assert async_checks == []

        # Valid selected field succeeds with 204 even when unselected field is invalid
        only_name_ok = await client.with_precognition("name").post(
            "/signup", json={"name": "Alice", "email": "bad-email"}
        )
        only_name_ok.assert_successful_precognition()
        assert async_checks == []
        assert side_effects == []

        # Non-precognitive request runs side effects normally
        real = await client.post("/signup", json={"name": "Alice", "email": "alice@example.com"})
        real.assert_created()
        assert side_effects == ["alice@example.com"]


async def test_precognition_short_circuit_handled_by_kernel_directly() -> None:
    """Even without HandlePrecognition middleware, Kernel handles PrecognitionShortCircuit."""
    side_effects: list[str] = []

    class _Ping(BaseModel):
        msg: str

    router = Router()

    async def ping(request: Any) -> Any:
        payload = await request.validate(_Ping)
        side_effects.append(payload.msg)
        return json_response({"msg": payload.msg})

    router.post("/ping", ping).precognitive()
    kernel = _asgi_app(router)
    async with await _httpx_client(kernel) as client:
        r = await client.post("/ping", json={"msg": "hi"}, headers={"Precognition": "true"})
        assert r.status_code == 204
        assert r.headers.get("Precognition") == "true"
        assert r.headers.get("Precognition-Success") == "true"
        assert side_effects == []
        assert not isinstance(PrecognitionShortCircuit(), ValidationError)


def test_test_response_assert_session_has() -> None:
    import httpx2

    resp = httpx2.Response(200, json={"ok": True})
    tr = TestResponse(resp, session_data={"user_id": 7, "flash": "hi"})
    tr.assert_session_has("user_id").assert_session_has("user_id", 7).assert_session_has(
        "flash", "hi"
    )
    with pytest.raises(AssertionError):
        tr.assert_session_has("missing")
    with pytest.raises(AssertionError):
        tr.assert_session_has("user_id", 99)
