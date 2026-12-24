"""Phase 0.5 tests for internal runtime contracts, scope isolation, JSON, and patterns."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel

from karu._internal.errors import (
    CSRFTokenMismatchError,
    MethodNotAllowedError,
    StartupError,
    TooManyAttemptsError,
)
from karu._internal.hostpattern import is_subdomain, is_valid_host, match_host, matches_wildcard
from karu._internal.json import (
    UNSET,
    SecretStr,
    Sometimes,
    decode_json,
    encode_json,
    html_safe_json_dumps,
)
from karu._internal.routepattern import (
    format_pattern,
    match_segments,
    parse_pattern,
    patterns_conflict,
    specificity_key,
)
from karu._internal.scope import (
    Finisher,
    FrozenClock,
    OnceStore,
    bind_tx,
    create_background_context,
    current_tx,
    current_unit,
    drop_cow_attrs,
    enter_unit,
    get_log_attrs,
    merge_cow_attrs,
    reset_tx,
    set_log_attrs,
    snapshot_for_finish,
)


class _FakeTx:
    def __init__(self) -> None:
        self.callbacks: list[Any] = []

    def after_commit(self, fn: Any) -> None:
        self.callbacks.append(fn)


class _FakeReporter:
    def __init__(self) -> None:
        self.errors: list[BaseException] = []

    async def report(self, exc: BaseException, **context: Any) -> None:
        self.errors.append(exc)


class _FakeApp:
    def __init__(self) -> None:
        self.clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
        self.error_reporter = _FakeReporter()


async def test_once_single_flight_and_forget_on_error() -> None:
    store = OnceStore()
    calls = 0

    async def compute() -> int:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return 42

    results = await asyncio.gather(
        store.get_or_compute("k", compute),
        store.get_or_compute("k", compute),
        store.get_or_compute("k", compute),
    )
    assert results == [42, 42, 42]
    assert calls == 1

    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ValueError("boom")
        return "ok"

    with pytest.raises(ValueError, match="boom"):
        await store.get_or_compute("flaky", flaky)
    assert await store.get_or_compute("flaky", flaky) == "ok"
    assert attempts == 2


async def test_once_detects_direct_and_mutual_cycles() -> None:
    store = OnceStore()

    async def self_cycle() -> int:
        return await store.get_or_compute("a", self_cycle)

    with pytest.raises(RuntimeError, match="cyclic dependency"):
        await store.get_or_compute("a", self_cycle)

    started_a = asyncio.Event()
    started_b = asyncio.Event()

    async def comp_a() -> int:
        started_a.set()
        await started_b.wait()
        return await store.get_or_compute("mb", comp_b)

    async def comp_b() -> int:
        started_b.set()
        await started_a.wait()
        return await store.get_or_compute("ma", comp_a)

    with pytest.raises(RuntimeError, match="cyclic dependency"):
        await asyncio.gather(
            store.get_or_compute("ma", comp_a),
            store.get_or_compute("mb", comp_b),
        )


async def test_finisher_order_replace_reregister_post_close_and_clears_tx() -> None:
    app = _FakeApp()
    order: list[str] = []
    seen_tx: list[object] = []

    async with enter_unit(app) as unit:
        assert unit.finisher is not None
        tx = _FakeTx()
        token = bind_tx(tx)
        try:
            snap1 = snapshot_for_finish()

            async def first() -> None:
                seen_tx.append(current_tx())
                order.append("first")

                async def nested() -> None:
                    order.append("nested")

                assert unit.finisher is not None
                unit.finisher.register(nested, snapshot_for_finish())

            async def replaced_old() -> None:
                order.append("old")

            async def replaced_new() -> None:
                order.append("new")
                raise RuntimeError("finish failed")

            async def last() -> None:
                order.append("last")

            unit.finisher.register(first, snap1)
            unit.finisher.register_for("k", replaced_old, snapshot_for_finish())
            unit.finisher.register(last, snapshot_for_finish())
            unit.finisher.register_for("k", replaced_new, snapshot_for_finish())

            await unit.finisher.drain(app.error_reporter)
            assert order == ["first", "new", "last", "nested"]
            assert seen_tx == [None]
            assert len(app.error_reporter.errors) == 1
            assert isinstance(app.error_reporter.errors[0], RuntimeError)

            # Still open after drain()
            unit.finisher.register(lambda: order.append("after_drain"), snapshot_for_finish())
        finally:
            reset_tx(token)

    assert order[-1] == "after_drain"
    assert isinstance(unit.finisher, Finisher)
    assert unit.finisher.is_closed
    with pytest.raises(RuntimeError, match="already finished"):
        unit.finisher.register(lambda: None, snapshot_for_finish())


async def test_taskgroup_cow_log_attrs_and_background_context() -> None:
    app = _FakeApp()
    async with enter_unit(app, request="live-req") as unit:
        set_log_attrs(merge_cow_attrs(get_log_attrs(), {"req": "r1"}))

        async def child(label: str) -> dict[str, Any]:
            set_log_attrs(merge_cow_attrs(get_log_attrs(), {"task": label}))
            await asyncio.sleep(0.005)
            return dict(get_log_attrs())

        async with asyncio.TaskGroup() as tg:
            t1 = tg.create_task(child("one"))
            t2 = tg.create_task(child("two"))

        assert t1.result() == {"req": "r1", "task": "one"}
        assert t2.result() == {"req": "r1", "task": "two"}
        assert dict(get_log_attrs()) == {"req": "r1"}
        assert dict(drop_cow_attrs(get_log_attrs(), ("req",))) == {}

        tx = _FakeTx()
        tok = bind_tx(tx)
        try:
            bg_ctx = create_background_context(unit)
        finally:
            reset_tx(tok)

        async def verify_bg() -> tuple[object, object, dict[str, Any], bool]:
            bg_unit = current_unit()
            assert bg_unit is not None
            return (
                bg_unit.request,
                current_tx(),
                dict(get_log_attrs()),
                bg_unit.finisher is not unit.finisher,
            )

        req, active_tx, attrs, fresh_finisher = await asyncio.create_task(
            verify_bg(), context=bg_ctx
        )
        assert req is None
        assert active_tx is None
        assert attrs == {"req": "r1"}
        assert fresh_finisher is True


def test_json_secret_refusal_hidden_fields_and_html_safe_dumps() -> None:
    secret = SecretStr("top-secret-value")
    assert "top-secret-value" not in repr(secret)
    assert "top-secret-value" not in str(secret)
    assert secret.get_secret_value() == "top-secret-value"

    with pytest.raises(TypeError, match="Refusing to serialize"):
        encode_json({"api_key": secret})

    @dataclass
    class UserPayload:
        name: str
        password: str
        balance: Decimal
        id: UUID
        _karu_hidden_fields: frozenset[str] = frozenset({"password"})

    raw = encode_json(
        UserPayload(
            name="Ada",
            password="hashed-password",
            balance=Decimal("12.34"),
            id=UUID("12345678-1234-5678-1234-567812345678"),
        )
    )
    decoded = decode_json(raw)
    assert decoded == {
        "name": "Ada",
        "balance": "12.34",
        "id": "12345678-1234-5678-1234-567812345678",
    }

    safe = html_safe_json_dumps({"html": "</script><script>alert('&')</script>\u2028\u2029"})
    assert "<" not in safe
    assert ">" not in safe
    assert "&" not in safe
    assert "\u2028" not in safe
    assert "\u2029" not in safe
    assert decode_json(safe)["html"] == "</script><script>alert('&')</script>\u2028\u2029"


def test_sometimes_with_pydantic_model() -> None:
    class PatchPost(BaseModel):
        title: Sometimes[str] = Sometimes(UNSET)
        note: Sometimes[str | None] = Sometimes(UNSET)

    omitted = PatchPost.model_validate({})
    assert not omitted.title.is_set
    assert not omitted.note.is_set
    assert decode_json(encode_json(omitted)) == {}

    explicit_null = PatchPost.model_validate({"title": "Hi", "note": None})
    assert explicit_null.title.value == "Hi"
    assert explicit_null.note.is_set
    assert explicit_null.note.value is None
    assert decode_json(encode_json(explicit_null)) == {"title": "Hi", "note": None}


def test_host_patterns_and_route_conflict_matrix() -> None:
    assert is_valid_host("example.com:8080")
    assert is_valid_host("[::1]:8000")
    assert not is_valid_host("example.com:@evil.com")
    assert not is_valid_host("example.com:99999")
    assert is_subdomain("app.example.com", "example.com")
    assert not is_subdomain("example.com", "example.com")
    assert match_host("*.example.com", "api.example.com")
    assert not match_host("*.example.com", "example.com")
    assert matches_wildcard("items.0.sku", "*.sku")

    p_static = parse_pattern("/users/active")
    p_param = parse_pattern("/users/{id}")
    p_other_param = parse_pattern("/users/{user}")
    with pytest.raises(ValueError, match=r"\{path:path\}"):
        parse_pattern("/files/{path...}")
    p_wild = parse_pattern("/files/{path:path}")
    p_wild_static = parse_pattern("/files/health")
    p_ambig_a = parse_pattern("/users/{a}/posts")
    p_ambig_b = parse_pattern("/users/active/{b}")
    p_opt = parse_pattern("/archive/{page?}")

    assert not patterns_conflict(p_static, p_param)
    assert patterns_conflict(p_param, p_other_param)
    assert not patterns_conflict(p_wild, p_wild_static)
    assert patterns_conflict(p_ambig_a, p_ambig_b)
    assert patterns_conflict(p_opt, parse_pattern("/archive"))
    assert specificity_key(p_static) > specificity_key(p_param)
    assert specificity_key(p_param) > specificity_key(p_wild)
    assert match_segments(p_wild.segments, ("files", "a", "b.txt")) == {"path": "a/b.txt"}
    assert format_pattern(p_opt, {}) == "/archive"
    assert format_pattern(p_opt, {"page": 2}) == "/archive/2"


def test_errors_and_clock() -> None:
    startup = StartupError([ValueError("bad env"), KeyError("missing")])
    assert "2 errors" in str(startup)
    assert CSRFTokenMismatchError().headers == {"X-CSRF-Error": "token-mismatch"}
    assert MethodNotAllowedError(["GET", "HEAD"]).headers == {"Allow": "GET, HEAD"}
    assert TooManyAttemptsError(retry_after=30).headers == {"Retry-After": "30"}

    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    clock.travel(timedelta(hours=2))
    assert clock.now() == datetime(2026, 6, 1, 14, 0, tzinfo=UTC)
    clock.reset()
    assert clock.now().tzinfo == UTC
