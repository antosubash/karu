"""Phase 1 Slice A tests: date, str, config, log, crypt, cookie, and urls."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from pydantic import BaseModel
from pydantic_core import PydanticSerializationError

from karu import config, cookie, crypt, dates, log, urls
from karu import strings as kstr
from karu._internal.errors import ExpiredSignatureError, InvalidSignatureError, ScopeError
from karu._internal.json import SecretStr, encode_json
from karu._internal.protocols import EncrypterProtocol, JsonSecretRefusal
from karu._internal.scope import FrozenClock, enter_unit


class _FakeApp:
    def __init__(
        self,
        *,
        cfg: config.Config | None = None,
        clock: FrozenClock | None = None,
        logger: Any = None,
        encrypter: crypt.Encrypter | None = None,
    ) -> None:
        self.config = cfg if cfg is not None else config.default()
        self.clock = clock if clock is not None else FrozenClock(datetime(2026, 5, 10, tzinfo=UTC))
        self.logger = logger
        self.encrypter = encrypter


@dataclass(frozen=True, slots=True)
class _UserKey:
    user_id: int

    def route_key(self) -> int:
        return self.user_id

    def route_key_name(self) -> str:
        return "user"


@dataclass(frozen=True, slots=True)
class _PostKey:
    slug: str

    def route_key(self) -> str:
        return self.slug

    def route_key_name(self) -> str:
        return "post"


@dataclass(frozen=True, slots=True)
class _FakeRequest:
    scope: dict[str, Any]


async def test_date_clock_travel_and_calendar_helpers() -> None:
    outside = dates.now()
    assert outside.tzinfo == UTC

    clock = FrozenClock(datetime(2026, 1, 31, 12, 30, 0, tzinfo=UTC))
    app = _FakeApp(clock=clock)

    async with enter_unit(app):
        assert dates.now() == datetime(2026, 1, 31, 12, 30, 0, tzinfo=UTC)
        assert dates.today() == datetime(2026, 1, 31, tzinfo=UTC).date()
        assert dates.is_past(datetime(2026, 1, 31, 12, 0, tzinfo=UTC))
        assert dates.is_future(datetime(2026, 1, 31, 13, 0, tzinfo=UTC))
        assert dates.is_today("2026-01-31T23:59:00Z")
        assert not dates.is_today("2026-02-01T00:00:00Z")
        assert dates.start_of_day() == datetime(2026, 1, 31, 0, 0, 0, tzinfo=UTC)
        assert dates.end_of_day() == datetime(2026, 1, 31, 23, 59, 59, 999999, tzinfo=UTC)
        assert dates.add_days(dates.now(), 2) == datetime(2026, 2, 2, 12, 30, tzinfo=UTC)
        assert dates.add_hours(dates.now(), 3) == datetime(2026, 1, 31, 15, 30, tzinfo=UTC)
        assert dates.add_minutes(dates.now(), 45) == datetime(2026, 1, 31, 13, 15, tzinfo=UTC)
        assert dates.add_months("2026-01-31T10:00:00Z", 1) == datetime(
            2026, 2, 28, 10, 0, tzinfo=UTC
        )
        assert dates.add_months("2024-01-31T10:00:00Z", 1) == datetime(
            2024, 2, 29, 10, 0, tzinfo=UTC
        )
        assert dates.add_months("2026-01-15T10:00:00Z", -2) == datetime(
            2025, 11, 15, 10, 0, tzinfo=UTC
        )
        assert dates.diff_in_days("2026-02-03T12:00:00Z", "2026-01-31T12:00:00Z") == 3
        assert dates.diff_in_seconds("2026-01-31T12:31:00Z", dates.now()) == 60.0

        clock.travel(timedelta(hours=5))
        assert dates.now() == datetime(2026, 1, 31, 17, 30, 0, tzinfo=UTC)


async def test_str_case_and_clock_aware_ids() -> None:
    assert kstr.snake("HTTPServerError") == "http_server_error"
    assert kstr.camel("hello_world_test") == "helloWorldTest"
    assert kstr.studly("hello-world_test") == "HelloWorldTest"
    assert kstr.kebab("getHTTPResponse") == "get-http-response"
    assert kstr.slug("Café & Crème Brûlée!") == "cafe-creme-brulee"
    assert kstr.squish("  hello   \t\n world  ") == "hello world"
    assert kstr.mask("1234567890", "*", 2, 4) == "12****7890"
    assert kstr.mask("secret", "*", -4) == "se****"
    assert kstr.limit("abcdef", 4, "..") == "abcd.."
    assert kstr.resembles("items.0.sku", "*.sku")
    assert kstr.is_match("/api/v1/users", "/api/*")

    rand = kstr.random(24)
    assert len(rand) == 24
    assert rand.isalnum()

    pwd = kstr.password(24)
    assert len(pwd) == 24
    assert any(ch.isalpha() for ch in pwd)
    assert any(ch.isdigit() for ch in pwd)
    assert any(not ch.isalnum() for ch in pwd)

    parsed_v4 = UUID(kstr.uuid4())
    assert parsed_v4.version == 4

    t1 = datetime(2026, 3, 1, 0, 0, 0, tzinfo=UTC)
    clock = FrozenClock(t1)
    async with enter_unit(_FakeApp(clock=clock)):
        u1 = UUID(kstr.uuid7())
        assert u1.version == 7
        assert u1.variant == "specified in RFC 4122"
        assert (u1.int >> 80) == int(t1.timestamp() * 1000)

        l1 = kstr.ulid()
        assert len(l1) == 26
        assert l1 == l1.lower()
        assert re.fullmatch(r"[0-9a-hjkmnp-tv-z]{26}", l1) is not None

        clock.travel(timedelta(seconds=30))
        u2 = UUID(kstr.uuid7())
        l2 = kstr.ulid()
        assert (u2.int >> 80) == int((t1 + timedelta(seconds=30)).timestamp() * 1000)
        assert u2.int > u1.int
        assert l2 > l1


async def test_config_env_aggregation_immutability_and_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KARU_ONLY_DOTENV", raising=False)
    monkeypatch.setenv("KARU_OVERRIDE_ME", "from-os")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "KARU_ONLY_DOTENV=from-file",
                "KARU_OVERRIDE_ME=from-file",
                "SERVER_PORT=not-an-int",
                "APP_DEBUG=maybe",
                "METRICS_ENABLED=maybe",
                "QUEUE_RETRY_AFTER=2.5m",
                "QUEUE_TIMEOUT=500ms",
                "CORS_ALLOWED_ORIGINS=https://a.example, https://b.example",
                "APP_KEY=base64:super-secret-placeholder",
                "DB_IDLE_PING=1.5h",
                "SERVER_SHUTDOWN_TIMEOUT=45",
            ]
        ),
        encoding="utf-8",
    )

    before = dict(os.environ)
    nested = tmp_path / "sub" / "dir"
    nested.mkdir(parents=True)
    assert config.find_root(nested) == tmp_path.resolve()

    env = config.read_env(tmp_path)
    assert dict(os.environ) == before
    assert "KARU_ONLY_DOTENV" not in os.environ
    assert env.string("KARU_ONLY_DOTENV") == "from-file"
    assert env.string("KARU_OVERRIDE_ME") == "from-os"
    assert env.duration("QUEUE_RETRY_AFTER") == 150.0
    assert env.duration("QUEUE_TIMEOUT") == 0.5
    assert env.duration("DB_IDLE_PING") == 5400.0
    assert env.duration("SERVER_SHUTDOWN_TIMEOUT") == 45.0

    cfg = config.from_env(env)
    assert len(env.errors) == 3
    assert cfg.server.port == 8000
    assert cfg.app.debug is False
    assert cfg.metrics.enabled is False
    assert cfg.server.trusted_proxies == ()
    assert cfg.database.sticky is True
    assert cfg.hashing.max_concurrency == 4
    assert cfg.cors.allowed_origins == ("https://a.example", "https://b.example")
    assert isinstance(cfg.app.key, SecretStr)
    assert "super-secret-placeholder" not in repr(cfg.app.key)

    test_env = config.read_testing_env({"APP_URL": "https://test.example"})
    test_cfg = config.from_env(test_env)
    assert test_cfg.app.url == "https://test.example"
    assert test_cfg.app.env == "testing"
    assert test_cfg.log.channel == "discard"

    with pytest.raises(ScopeError):
        config.current()

    async with enter_unit(_FakeApp(cfg=test_cfg)):
        assert config.current() == test_cfg


def test_env_non_underscored_aliases_match_underscored_getters() -> None:
    env = config.Env(
        {
            "PORT": "8080",
            "RATIO": "0.75",
            "FEATURE": "yes",
            "HOSTS": "a.example, b.example , ",
            "PIPE_HOSTS": "x|y",
            "BAD_INT": "nope",
            "BAD_FLOAT": "nan",
            "BAD_BOOL": "maybe",
        }
    )
    assert env.int("PORT", default=8000) == 8080
    assert env.int("MISSING_INT", default=8000) == 8000
    assert env.int_("PORT", default=8000) == 8080

    assert env.float("RATIO", default=1.0) == 0.75
    assert env.float("MISSING_FLOAT", default=1.0) == 1.0
    assert env.float_("RATIO", default=1.0) == 0.75

    assert env.bool("FEATURE", default=False) is True
    assert env.bool("MISSING_BOOL", default=True) is True
    assert env.bool_("FEATURE", default=False) is True

    assert env.list("HOSTS") == ("a.example", "b.example")
    assert env.list("PIPE_HOSTS", sep="|") == ("x", "y")
    assert env.list("MISSING_LIST", default=("d",)) == ("d",)
    assert env.list_("HOSTS") == ("a.example", "b.example")

    assert env.int("BAD_INT", default=42) == 42
    assert env.float("BAD_FLOAT", default=1.5) == 1.5
    assert env.bool("BAD_BOOL", default=False) is False
    assert len(env.errors) == 3


async def test_log_isolation_scrubber_daily_and_wrap(tmp_path: Path) -> None:
    stream_a = io.StringIO()
    stream_b = io.StringIO()
    logger_a = log.create_logger(
        config.LogConfig(channel="stderr", level="DEBUG"),
        env="production",
        stream=stream_a,
    )
    logger_b = log.create_logger(
        config.LogConfig(channel="stderr", level="DEBUG"),
        env="production",
        stream=stream_b,
    )
    app_a = _FakeApp(logger=logger_a)
    app_b = _FakeApp(logger=logger_b)

    async def run_app(app: _FakeApp, req_id: str, secret_val: str) -> dict[str, Any]:
        async with enter_unit(app):
            log.with_(request_id=req_id)
            log.with_hidden(job_tenant=f"tenant-{req_id}")
            assert log.value("request_id") == req_id
            assert log.hidden() == {"job_tenant": f"tenant-{req_id}"}

            async def child(label: str) -> None:
                log.with_(branch=label)
                await asyncio.sleep(0.005)
                log.info(
                    "handled",
                    password=secret_val,
                    nested={
                        "X-CSRF-Token": "csrf-secret",
                        "api_key": "k-secret",
                        "items": [
                            {"Authorization": "Bearer abc"},
                            SecretStr("nested-secret"),
                            crypt.Encrypted("enc-secret"),
                            crypt.Hidden("hid-secret"),
                        ],
                    },
                )

            async with asyncio.TaskGroup() as tg:
                tg.create_task(child("c1"))
                tg.create_task(child("c2"))

            assert "branch" not in log.attrs()
            log.without("request_id")
            assert log.attrs() == {}
            log.without_hidden("job_tenant")
            assert log.hidden() == {}
            return {}

    await asyncio.gather(
        run_app(app_a, "req-a", "pw-a"),
        run_app(app_b, "req-b", "pw-b"),
    )

    records_a = [json.loads(line) for line in stream_a.getvalue().splitlines()]
    records_b = [json.loads(line) for line in stream_b.getvalue().splitlines()]
    assert {r["request_id"] for r in records_a} == {"req-a"}
    assert {r["branch"] for r in records_a} == {"c1", "c2"}
    assert {r["request_id"] for r in records_b} == {"req-b"}
    assert {r["branch"] for r in records_b} == {"c1", "c2"}

    raw_a = stream_a.getvalue()
    for leaked in ("pw-a", "csrf-secret", "k-secret", "Bearer abc", "nested-secret", "enc-secret"):
        assert leaked not in raw_a
    assert "hid-secret" not in raw_a
    assert records_a[0]["password"] == log.REDACTED
    assert records_a[0]["nested"]["X-CSRF-Token"] == log.REDACTED
    assert records_a[0]["nested"]["items"][0]["Authorization"] == log.REDACTED
    assert records_a[0]["nested"]["items"][1] == log.REDACTED
    assert records_a[0]["nested"]["items"][2] == log.REDACTED
    assert records_a[0]["nested"]["items"][3] == log.REDACTED

    daily_path = tmp_path / "logs" / "karu.log"
    daily = log.create_logger(
        config.LogConfig(channel="daily", level="INFO", path=str(daily_path), days=3),
        env="production",
    )
    daily.info("daily-check", token="secret-tok")
    daily._logger.close()
    content = "".join(p.read_text(encoding="utf-8") for p in daily_path.parent.glob("karu-*.log"))
    assert "daily-check" in content
    assert "secret-tok" not in content

    events: list[str] = []

    class _RecordingWrapper:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def info(self, event: str, **kw: Any) -> None:
            events.append(event)
            self._inner.info(event, **kw)

    discard_wrapped = log.create_logger(
        config.LogConfig(channel="discard"),
        handlers=[_RecordingWrapper],
    )
    discard_wrapped.info("wrapped-event")
    assert events == ["wrapped-event"]


async def test_crypt_rotation_domain_separation_and_wrappers() -> None:
    old_key = crypt.generate_key()
    new_key = crypt.generate_key()
    assert old_key.startswith("base64:")

    with pytest.raises(crypt.MissingKeyError):
        crypt.Encrypter("")
    with pytest.raises(ValueError, match="32 bytes"):
        crypt.Encrypter("short")

    old_enc = crypt.Encrypter(old_key)
    rotated = crypt.Encrypter(new_key, previous_keys=[old_key])
    assert isinstance(rotated, EncrypterProtocol)

    token = old_enc.encrypt_string("hello rotation")
    assert token.startswith("v1.")
    assert rotated.decrypt_string(token) == "hello rotation"

    data_token = rotated.encrypt({"user_id": 7, "roles": ["admin"]})
    assert rotated.decrypt(data_token) == {"user_id": 7, "roles": ["admin"]}

    cookie_ct = rotated.encrypt_bytes(b"cookie-val", domain="cookie")
    with pytest.raises(crypt.DecryptError):
        rotated.decrypt_bytes(cookie_ct, domain="crypt")

    with pytest.raises(crypt.InvalidPayloadError):
        rotated.decrypt_bytes("not-v1-prefix")
    with pytest.raises(crypt.InvalidPayloadError):
        rotated.decrypt_bytes("v1.AAAA")

    assert len(rotated.sign_keys(domain="signed-url")) == 2
    assert rotated.sign_keys(domain="signed-url") != rotated.sign_keys(domain="cookie")

    enc_wrap = crypt.Encrypted("super-secret")
    assert isinstance(enc_wrap, JsonSecretRefusal)
    assert enc_wrap.value == "super-secret"
    assert "super-secret" not in repr(enc_wrap)
    assert "super-secret" not in str(enc_wrap)
    with pytest.raises(TypeError, match="Refusing to serialize"):
        encode_json({"field": enc_wrap})

    hid_wrap = crypt.Hidden("hidden-val")
    assert hid_wrap.value == "hidden-val"
    assert "hidden-val" not in repr(hid_wrap)
    assert "hidden-val" not in str(hid_wrap)

    async with enter_unit(_FakeApp(encrypter=rotated)):
        sealed = crypt.encrypt_string("scoped")
        assert crypt.decrypt_string(sealed) == "scoped"
        assert crypt.decrypt(crypt.encrypt({"ok": True})) == {"ok": True}


def test_cookie_aad_binding_crlf_and_helpers() -> None:
    enc = crypt.Encrypter(crypt.generate_key())
    base = cookie.forever("karu_session", "abc123", domain="example.com")
    assert base.max_age == cookie.FOREVER_MAX_AGE
    rendered = base.to_header_value()
    assert "karu_session=abc123" in rendered
    assert "HttpOnly" in rendered
    assert "Secure" in rendered
    assert "SameSite=Lax" in rendered

    sess = cookie.session("sid", "xyz")
    assert sess.max_age is None and sess.expires is None

    forgotten = cookie.forget("karu_session")
    assert forgotten.value == ""
    assert forgotten.max_age == 0
    assert "Max-Age=0" in forgotten.to_header_value()

    sealed = cookie.encrypt(cookie.new("alpha", "payload"), enc)
    assert sealed.value != "payload"
    assert cookie.decrypt("alpha", sealed.value, enc) == "payload"

    with pytest.raises(crypt.DecryptError):
        cookie.decrypt("beta", sealed.value, enc)

    with pytest.raises(ValueError, match="CR, LF"):
        cookie.new("bad", "val\r\nSet-Cookie: evil=1")
    with pytest.raises(ValueError, match="Invalid cookie name"):
        cookie.new("bad;name", "val")


def test_cookie_to_header_value_matches_simple_cookie() -> None:
    """Fast-path and quoted Set-Cookie formatting match SimpleCookie byte for byte."""
    from email.utils import format_datetime
    from http.cookies import SimpleCookie

    expires = datetime(2030, 5, 1, 12, 30, 0, tzinfo=UTC)
    cases = [
        cookie.new("karu_session", "v1.ArRkTa_tPdLoppHvQ9k90MDLdmXnxNcIjeNVIw6w7O1lysgETg"),
        cookie.new(
            "fast_all_attrs",
            "abc123._-",
            max_age=7200,
            expires=expires,
            domain="example.com",
            path="/app",
            secure=False,
            httponly=False,
            samesite="strict",
        ),
        cookie.new("fast_empty_domain", "tok", domain="", path="", samesite="none", secure=True),
        cookie.new("empty", "", max_age=0, expires=expires, domain="example.com", path="/app"),
        cookie.new("quoted_space", "hello world", secure=False, httponly=False, samesite="strict"),
        cookie.new("quoted_eq", "abc=123;def", samesite="none", secure=True, domain=""),
        cookie.new("quoted_esc", 'a"b\\c', path="", domain=None),
        cookie.new("quoted_unicode", "héllo", max_age=3600),
    ]
    for item in cases:
        jar = SimpleCookie()
        jar[item.name] = item.value
        morsel = jar[item.name]
        if item.path:
            morsel["path"] = item.path
        if item.domain is not None:
            morsel["domain"] = item.domain
        if item.max_age is not None:
            morsel["max-age"] = str(item.max_age)
        if item.expires is not None:
            morsel["expires"] = format_datetime(item.expires, usegmt=True)
        if item.secure:
            morsel["secure"] = True
        if item.httponly:
            morsel["httponly"] = True
        morsel["samesite"] = item.samesite.capitalize()
        assert item.to_header_value() == morsel.OutputString()

    with pytest.raises(ValueError, match="control"):
        cookie.new("ctrl", "abc", path="/\x07bad").to_header_value()
    with pytest.raises(ValueError, match="control"):
        cookie.new("ctrl", "a b", path="/\x07bad").to_header_value()


def test_urls_raw_path_signing_duplicates_ignore_rotation_and_route_keys() -> None:
    old_key = crypt.generate_key()
    new_key = crypt.generate_key()
    old_enc = crypt.Encrypter(old_key)
    rotated_enc = crypt.Encrypter(new_key, previous_keys=[old_key])
    clock = FrozenClock(datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC))

    routes = {
        "users.posts.show": "/users/{user}/posts/{post}",
        "posts.show": "/posts/{id}",
    }
    gen_old = urls.Generator(
        "https://app.example.com",
        route_resolver=routes.get,
        encrypter=old_enc,
        clock=clock,
    )
    gen_rot = urls.Generator(
        "https://app.example.com",
        route_resolver=routes.get,
        encrypter=rotated_enc,
        clock=clock,
        ignore=("utm_source",),
    )

    assert gen_old.has("posts.show")
    assert not gen_old.has("missing")
    # RouteKeyable params work in any order, plus extra named args become query params.
    assert (
        gen_old.route("users.posts.show", _PostKey("hello world"), _UserKey(42), tab="comments")
        == "https://app.example.com/users/42/posts/hello%20world?tab=comments"
    )
    # Single-param shorthand with RouteKeyable whose key name differs from {id}.
    assert gen_old.route("posts.show", _PostKey("intro")) == "https://app.example.com/posts/intro"

    with pytest.raises(ValueError, match="Reserved query parameter"):
        gen_old.signed_route("posts.show", 99, signature="forged")
    with pytest.raises(ValueError, match="Reserved query parameter"):
        gen_old.temporary_signed_url("/dl", 60, query={"expires": "9999999999"})

    signed = gen_old.temporary_signed_url("/files/hello world.pdf", timedelta(minutes=5))
    parts = urlsplit(signed)
    assert parts.path == "/files/hello%20world.pdf"
    raw_path = parts.path.encode("ascii")
    raw_query = parts.query.encode("ascii")

    # Key rotation + ignored query params succeed on raw bytes.
    gen_rot.verify(raw_path, raw_query + b"&utm_source=email")
    gen_rot.verify_request(_FakeRequest(scope={"raw_path": raw_path, "query_string": raw_query}))

    # Changing percent encoding breaks verification.
    with pytest.raises(InvalidSignatureError):
        gen_rot.verify(b"/files/hello world.pdf", raw_query)

    # Missing, duplicate signature, smuggling, and duplicate expires are rejected.
    with pytest.raises(InvalidSignatureError):
        gen_rot.verify(raw_path, b"expires=9999999999")
    with pytest.raises(InvalidSignatureError):
        gen_rot.verify(raw_path, raw_query + b"&signature=deadbeef")
    with pytest.raises(InvalidSignatureError):
        gen_rot.verify(raw_path, raw_query + b"&%73ignature=deadbeef")
    with pytest.raises(InvalidSignatureError):
        gen_rot.verify(raw_path, raw_query + b"&expires=9999999999")

    # Clock travel past expiry raises ExpiredSignatureError.
    clock.travel(timedelta(minutes=5))
    with pytest.raises(ExpiredSignatureError):
        gen_rot.verify(raw_path, raw_query)

    # Signed named route works cleanly.
    perm = gen_rot.signed_route("users.posts.show", _PostKey("p1"), _UserKey(7))
    perm_parts = urlsplit(perm)
    gen_rot.verify(perm_parts.path.encode("ascii"), perm_parts.query.encode("ascii"))


def test_models_and_sets_with_a_secret_are_refused_as_json() -> None:
    class Key(Enum):
        LIVE = SecretStr("sek")

    with pytest.raises(TypeError, match="Refusing to serialize"):
        encode_json({"key": Key.LIVE})

    class Login(BaseModel):
        token: SecretStr

    login = Login(token=SecretStr("sek"))
    assert login.model_dump()["token"].get_secret_value() == "sek"
    for dump in (login.model_dump_json, lambda: login.model_dump(mode="json")):
        with pytest.raises(PydanticSerializationError, match="Refusing to serialize"):
            dump()
    for values in ({SecretStr("sek")}, deque([SecretStr("sek")]), (SecretStr(v) for v in "ab")):
        with pytest.raises(TypeError, match="Refusing to serialize"):
            encode_json(values)
