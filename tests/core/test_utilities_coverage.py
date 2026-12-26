"""Unit tests for Karu utility packages: str, numeric, inspiring, once, lottery, number, urls."""

from __future__ import annotations

import asyncio
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, cast
from urllib.parse import urlsplit

import pytest

from karu import App, Options, inspiring, lottery, number, numeric
from karu import strings as kstr
from karu._internal.clock import FrozenClock
from karu._internal.errors import (
    ExpiredSignatureError,
    InvalidSignatureError,
    ScopeError,
)
from karu._internal.routepattern import parse_pattern
from karu.config.env import read_testing_env
from karu.crypt import Encrypter, MissingKeyError, generate_key
from karu.once import once, once_for
from karu.urls.generator import Generator, ResolvedRoute
from karu.urls.signed import canonical_message, sign_bytes, verify

# --- karu.strings ---


def test_str_case_slug_mask_limit_and_wildcards() -> None:
    assert kstr.snake("HTTPServerError") == "http_server_error"
    assert kstr.snake("helloWorld", delimiter=".") == "hello.world"
    assert kstr.kebab("UserProfileV2") == "user-profile-v-2"
    assert kstr.camel("user_profile_id") == "userProfileId"
    assert kstr.camel("---") == ""
    assert kstr.studly("api_token_v2") == "ApiTokenV2"

    assert kstr.slug("Café & Crème Brûlée!!") == "cafe-creme-brulee"
    for text, expected in (
        ("Café au lait", "cafe-au-lait"),
        ("من نحن", "من-نحن"),
        ("नमस्ते दुनिया", "नमस्ते-दुनिया"),
        ("Über 東京 guide", "uber-東京-guide"),
        ("أَهْلًا، بكم", "أَهْلًا-بكم"),
        ("cafe\u0301 \u200f\uff21\uff22\uff23 x_y!!", "cafe-abc-x-y"),
        ("!!", ""),
        ("\u0627\u219a", "\u0627"),
        ("二〇二四", "二〇二四"),
    ):
        made = kstr.slug(text, allow_unicode=True)
        assert made == unicodedata.normalize("NFC", expected), text
        assert kstr.slug(made, allow_unicode=True) == made
    assert kstr.slug("Hello World", separator="_") == "hello_world"
    assert kstr.squish("  hello\t\n  karu   world  ") == "hello karu world"

    assert kstr.mask("secret-token", "*", 2, 4) == "se****-token"
    assert kstr.mask("secret-token", "*", -5) == "secret-*****"
    assert kstr.mask("short", "*", -99, 2) == "**ort"
    assert kstr.mask("short", "*", 99) == "short"
    assert kstr.mask("short", "*", 1, 0) == "short"
    assert kstr.mask("", "*") == ""
    assert kstr.mask("short", "") == "short"

    assert kstr.limit("hello world", 5) == "hello..."
    assert kstr.limit("hello", 5) == "hello"
    assert kstr.limit("hello", 0, end="!") == "!"

    assert kstr.resembles("api.v1.users", "api.*.users") is True
    assert kstr.is_match("api.v1.posts", "api.*.users") is False


def test_str_inflect_plural_and_singular() -> None:
    # Regular, consonant+y, sibilants, single-z doubling
    assert kstr.plural("cat") == "cats"
    assert kstr.plural("city") == "cities"
    assert kstr.plural("box") == "boxes"
    assert kstr.plural("church") == "churches"
    assert kstr.plural("fez") == "fezzes"
    assert kstr.plural("buzz") == "buzzes"

    # Irregulars, uncountables, compound words, case preservation
    assert kstr.plural("child") == "children"
    assert kstr.plural("Person") == "People"
    assert kstr.plural("MATRIX") == "MATRICES"
    assert kstr.plural("user_status") == "user_statuses"
    assert kstr.plural("sheep") == "sheep"
    assert kstr.plural("children") == "children"  # already irregular plural
    assert kstr.plural("   ") == "   "
    assert kstr.plural("item123") == "item123"

    # Count-aware plural
    assert kstr.plural("items", count=1) == "item"
    assert kstr.plural("items", count=-1) == "item"
    assert kstr.plural("item", count=0) == "items"
    assert kstr.plural("item", count=2) == "items"

    # Singularization
    assert kstr.singular("cats") == "cat"
    assert kstr.singular("cities") == "city"
    assert kstr.singular("boxes") == "box"
    assert kstr.singular("churches") == "church"
    assert kstr.singular("People") == "Person"
    assert kstr.singular("sheep") == "sheep"
    assert kstr.singular("status") == "status"
    assert kstr.singular("class") == "class"
    assert kstr.singular("a") == "a"
    assert kstr.singular("child") == "child"


def test_str_ids_and_password_generators() -> None:
    assert len(kstr.random(24)) == 24
    assert kstr.random(0) == ""
    with pytest.raises(ValueError, match="non-negative"):
        kstr.random(-1)

    pw = kstr.password(16, letters=True, numbers=True, symbols=True)
    assert len(pw) == 16
    assert any(c.isalpha() for c in pw)
    assert any(c.isdigit() for c in pw)
    assert any(not c.isalnum() for c in pw)

    digits_only = kstr.password(8, letters=False, numbers=True, symbols=False)
    assert len(digits_only) == 8 and digits_only.isdigit()

    with pytest.raises(ValueError, match="at least 1"):
        kstr.password(0)
    with pytest.raises(ValueError, match="At least one"):
        kstr.password(8, letters=False, numbers=False, symbols=False)

    u4 = uuid.UUID(kstr.uuid4())
    assert u4.version == 4

    u7 = uuid.UUID(kstr.uuid7())
    assert u7.version == 7

    ul = kstr.ulid()
    assert len(ul) == 26
    assert ul == ul.lower()


# --- karu.numeric ---


def test_numeric_parse_from_int_quantize_db_and_json() -> None:
    assert numeric.zero() == Decimal("0")
    assert numeric.parse(" 12.340 ") == Decimal("12.340")
    assert numeric.parse(42) == Decimal("42")
    assert numeric.parse(0.1) == Decimal("0.1")
    assert numeric.parse(Decimal("3.5")) == Decimal("3.5")

    for bad in (True, False, "", "   ", "not-a-num", float("nan"), float("inf"), Decimal("NaN")):
        with pytest.raises(ValueError):
            numeric.parse(cast(Any, bad))
    with pytest.raises(ValueError, match="Cannot parse Decimal"):
        numeric.parse(cast(Any, object()))

    assert numeric.from_int(1999, scale=2) == Decimal("19.99")
    assert numeric.from_int(-50, scale=2) == Decimal("-0.50")
    assert numeric.from_int(7, scale=0) == Decimal("7")
    with pytest.raises(ValueError):
        numeric.from_int(cast(Any, True))
    with pytest.raises(ValueError):
        numeric.from_int(10, scale=-1)

    assert numeric.quantize(Decimal("1.235"), places=2) == Decimal("1.24")
    assert numeric.quantize(Decimal("1.239"), places=2, rounding=ROUND_DOWN) == Decimal("1.23")
    assert numeric.quantize(Decimal("1.6"), places=0) == Decimal("2")
    with pytest.raises(ValueError):
        numeric.quantize(cast(Any, 1.5))
    with pytest.raises(ValueError):
        numeric.quantize(Decimal("1.0"), places=-1)

    assert numeric.from_db(None) is None
    assert numeric.from_db("9.95") == Decimal("9.95")
    assert numeric.from_db(Decimal("4.2")) == Decimal("4.2")
    with pytest.raises(TypeError):
        numeric.from_db(True)
    with pytest.raises(TypeError):
        numeric.from_db(object())

    assert numeric.to_json_str(Decimal("1E-4")) == "0.0001"
    with pytest.raises(ValueError):
        numeric.to_json_str(cast(Any, 123))
    with pytest.raises(ValueError):
        numeric.to_json_str(Decimal("Infinity"))


# --- karu.inspiring ---


def test_inspiring_quotes() -> None:
    all_quotes = inspiring.quotes()
    assert all_quotes is inspiring.QUOTES
    assert len(all_quotes) >= 10
    picked = inspiring.quote()
    assert picked in all_quotes


# --- karu.once ---


async def test_once_and_once_for_single_flight_and_scope_isolation() -> None:
    calls = 0

    @once
    async def load_config() -> int:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return calls

    keyed_calls: list[str] = []

    @once_for
    async def load_user(user_id: str) -> str:
        keyed_calls.append(user_id)
        await asyncio.sleep(0.01)
        return f"user:{user_id}"

    with pytest.raises(ScopeError):
        await load_config()
    with pytest.raises(ScopeError):
        await load_user("1")

    app = App(Options(env=read_testing_env()))
    try:
        async with app.scope():
            # Concurrent calls share a single in-flight computation
            r1, r2 = await asyncio.gather(load_config(), load_config())
            assert r1 == r2 == 1
            assert calls == 1

            u1, u2, u3 = await asyncio.gather(load_user("a"), load_user("a"), load_user("b"))
            assert (u1, u2, u3) == ("user:a", "user:a", "user:b")
            assert keyed_calls == ["a", "b"]

        # A fresh UnitScope recomputes cleanly
        async with app.scope():
            assert await load_config() == 2
            assert calls == 2
    finally:
        await app.close()


# --- karu.lottery ---


def test_lottery_overrides_callbacks_and_validation() -> None:
    assert lottery.odds(0, 10).choose() is False
    assert lottery.odds(10, 10).choose() is True
    assert lottery.odds(0.0).choose() is False
    assert lottery.odds(1.0).choose() is True

    with lottery.always_win():
        assert lottery.odds(0, 100).winner(lambda: "won").loser(lambda: "lost").choose() == "won"
        assert lottery.odds(1, 100).choose(3) == [True, True, True]

    with lottery.always_lose():
        assert lottery.odds(100, 100).winner(lambda: "won").loser(lambda: "lost").choose() == "lost"

    with lottery.fix([True, False]):
        assert lottery.odds(1, 2).choose(4) == [True, False, True, False]

    # Float odds with out_of exercises float probability branch
    with lottery.always_win():
        assert lottery.odds(0.5, 2).choose() is True
    assert isinstance(lottery.odds(0.5, 2).choose(), bool)
    assert isinstance(lottery.odds(1, 2).choose(), bool)

    with pytest.raises(ValueError, match="non-empty"), lottery.fix([]):
        pass
    with pytest.raises(ValueError, match="non-negative"):
        lottery.odds(-1)
    with pytest.raises(ValueError, match="between 0 and 1"):
        lottery.odds(1.5)
    with pytest.raises(ValueError, match="greater than 0"):
        lottery.odds(1, 0)
    with pytest.raises(ValueError, match="finite"):
        lottery.odds(float("nan"))
    with pytest.raises(TypeError):
        lottery.odds(cast(Any, True))
    with pytest.raises(ValueError, match="at least 1"):
        lottery.odds(1, 2).choose(0)


# --- karu.number ---


def test_number_formatting_and_validation() -> None:
    assert number.format(1234567.891, precision=2) == "1,234,567.89"
    assert number.format(1234.5, max_precision=3) == "1,234.5"
    assert number.format(1234.5, precision=2, max_precision=4) == "1,234.50"
    assert number.format(-0.0001, precision=2) == "0.00"
    assert number.format(1234567.89, precision=2, group_sep=".", decimal_sep=",") == "1.234.567,89"

    assert number.currency(1234.5) == "$1,234.50"
    assert number.currency(-42.5, currency="eur") == "-€42.50"
    assert number.currency(100, currency="CHF", precision=0) == "CHF 100"
    assert number.cents(1999) == "$19.99"
    assert number.cents(-50, currency="GBP") == "-£0.50"

    assert number.file_size(512) == "512 B"
    assert number.file_size(1024) == "1 KB"
    assert number.file_size(1536, precision=1) == "1.5 KB"
    assert number.file_size(1024**2 * 2.5, max_precision=2) == "2.5 MB"

    assert number.abbreviate(999) == "999"
    assert number.abbreviate(1_500, precision=1) == "1.5K"
    assert number.abbreviate(2_500_000, max_precision=2) == "2.5M"
    assert number.abbreviate(-3_000_000_000) == "-3B"

    assert number.percentage(45.67, precision=1) == "45.7%"
    assert number.percentage(100) == "100%"

    assert [number.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, -1)] == [
        "1st",
        "2nd",
        "3rd",
        "4th",
        "11th",
        "12th",
        "13th",
        "21st",
        "22nd",
        "23rd",
        "-1st",
    ]

    assert number.clamp(5, 1, 10) == 5
    assert number.clamp(-2, 1, 10) == 1
    assert number.clamp(99, 1, 10) == 10
    with pytest.raises(ValueError, match="less than or equal"):
        number.clamp(5, 10, 1)

    with pytest.raises(ValueError, match="Boolean"):
        number.format(cast(Any, True))
    with pytest.raises(ValueError, match="finite"):
        number.format(float("inf"))
    with pytest.raises(TypeError):
        number.format(cast(Any, "123"))
    with pytest.raises(ValueError, match="max_precision"):
        number.format(1.23, precision=3, max_precision=1)
    with pytest.raises(TypeError):
        number.cents(cast(Any, True))
    with pytest.raises(TypeError):
        number.ordinal(cast(Any, True))


# --- karu.urls ---


@dataclass(frozen=True)
class _RouteModel:
    slug: str

    def route_key_name(self) -> str:
        return "post"

    def route_key(self) -> str:
        return self.slug


def test_urls_generator_routes_signed_urls_and_security_guards() -> None:
    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC))
    key_old = generate_key()
    key_new = generate_key()
    enc_old = Encrypter(key_old)
    enc_rotated = Encrypter(key_new, previous_keys=(key_old,))

    routes: dict[str, Any] = {
        "posts.show": "/posts/{post}",
        "tenant.home": ResolvedRoute(
            pattern=parse_pattern("/t/{tenant}"),
            domain="app.example.test",
        ),
    }

    gen = Generator(
        "https://example.test/",
        route_resolver=routes.get,
        encrypter=enc_old,
        clock=clock,
        ignore=("utm_source",),
    )

    assert gen.has("posts.show") is True
    assert gen.has("missing") is False
    assert gen.to("/docs", {"page": 2, "tag": ["a", "b"], "skip": None}) == (
        "https://example.test/docs?page=2&tag=a&tag=b"
    )
    assert gen.to("https://cdn.example.test/a.js", {"v": 1}) == "https://cdn.example.test/a.js?v=1"
    assert gen.to("//cdn.example.test/a.js") == "//cdn.example.test/a.js"
    assert gen.route("posts.show", _RouteModel("hello-world"), ref="nav") == (
        "https://example.test/posts/hello-world?ref=nav"
    )
    assert gen.route("tenant.home", "acme") == "https://app.example.test/t/acme"

    with pytest.raises(KeyError):
        gen.route("nonexistent")
    with pytest.raises(ValueError, match="Too many positional"):
        gen.route("posts.show", "a", "b")

    # Permanent signed route + ignored query param + key rotation verification
    signed = gen.signed_route("posts.show", "hello", tab="info")
    parts = urlsplit(signed)
    gen.verify(parts.path, parts.query + "&utm_source=newsletter")

    gen_rotated = Generator("https://example.test", encrypter=enc_rotated, clock=clock)
    gen_rotated.verify(parts.path, parts.query)

    # Temporary signed URL expires when clock advances
    temp_url = gen.temporary_signed_url("/download/1", timedelta(seconds=60))
    tparts = urlsplit(temp_url)
    gen.verify(tparts.path, tparts.query)

    clock.travel(timedelta(seconds=61))
    with pytest.raises(ExpiredSignatureError):
        gen.verify(tparts.path, tparts.query)

    # Reserved query param rejection & missing encrypter
    with pytest.raises(ValueError, match="Reserved query parameter"):
        gen.temporary_signed_url("/x", 60, query={"signature": "forged"})
    with pytest.raises(MissingKeyError):
        Generator("https://example.test").temporary_signed_url("/x", 60)

    # Tampering, duplicate params, and percent-encoded smuggling rejected
    with pytest.raises(InvalidSignatureError, match="Missing"):
        verify(b"/x", b"a=1", encrypter=enc_old)
    with pytest.raises(InvalidSignatureError, match="Duplicate signature"):
        verify(b"/x", b"signature=aa&signature=bb", encrypter=enc_old)
    with pytest.raises(InvalidSignatureError, match="Malformed signature"):
        verify(b"/x", b"%73ignature=aa", encrypter=enc_old)
    with pytest.raises(InvalidSignatureError, match="Malformed expires"):
        verify(b"/x", b"%65xpires=123&signature=aa", encrypter=enc_old)
    with pytest.raises(InvalidSignatureError, match="Invalid signature"):
        verify(b"/x", b"signature=deadbeef", encrypter=enc_old)

    # verify_request supports ASGI scope and raw_path/raw_query attributes
    @dataclass
    class _FakeReq:
        scope: dict[str, bytes]

    gen.verify_request(
        _FakeReq(
            scope={
                "raw_path": parts.path.encode("utf-8"),
                "query_string": parts.query.encode("utf-8"),
            }
        )
    )
    with pytest.raises(InvalidSignatureError, match="raw ASGI"):
        gen.verify_request(object())

    # canonical_message & sign_bytes direct sanity check
    assert canonical_message(b"/a", b"b=2&a=1&signature=xyz") == b"/a?a=1&b=2"
    sig = sign_bytes(b"/a", b"a=1", enc_old)
    assert len(sig) == 64
