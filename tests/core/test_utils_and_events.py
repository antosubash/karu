"""Unit tests for Phase 2a Slice 2a-1: karu.number, karu.numeric, JSON Decimal, and karu.event."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import pytest

from karu import event, number, numeric
from karu._internal.errors import ScopeError
from karu._internal.json import decode_json, encode_client_json, encode_json
from karu._internal.scope import bind_tx, enter_unit, reset_tx
from karu.event import Dispatcher, ListenerRegistration

# ---------------------------------------------------------------------------
# karu.number
# ---------------------------------------------------------------------------


def test_number_format_grouping_separators_and_precision() -> None:
    assert number.format(1234567) == "1,234,567"
    assert number.format(-1234567) == "-1,234,567"
    assert number.format(1234567.891, precision=2) == "1,234,567.89"
    assert number.format(1234.5, precision=0) == "1,235"
    assert number.format(-1234.5, precision=0) == "-1,235"
    assert number.format(1234.5, precision=2) == "1,234.50"
    assert number.format(1234.56, max_precision=3) == "1,234.56"
    assert number.format(1234.500, max_precision=2) == "1,234.5"
    assert number.format(1234.000, max_precision=2) == "1,234"
    assert number.format(1234.5, precision=2, max_precision=4) == "1,234.50"
    assert number.format(1234.56789, precision=2, max_precision=4) == "1,234.5679"
    assert (
        number.format(Decimal("1234567.895"), precision=2, group_sep=".", decimal_sep=",")
        == "1.234.567,90"
    )
    assert number.format(1234567, group_sep="") == "1234567"
    assert number.format(-0.001, precision=2) == "0.00"
    assert number.format(-0.001, precision=0) == "0"
    assert number.format(Decimal("0.0000001")) == "0.0000001"


def test_number_format_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Boolean"):
        number.format(True)
    with pytest.raises(ValueError, match="finite"):
        number.format(float("nan"))
    with pytest.raises(ValueError, match="finite"):
        number.format(float("inf"))
    with pytest.raises(ValueError, match="precision"):
        number.format(1, precision=-1)
    with pytest.raises(ValueError, match="max_precision"):
        number.format(1, max_precision=-1)
    with pytest.raises(ValueError, match="max_precision"):
        number.format(1, precision=3, max_precision=2)


def test_number_currency_and_cents() -> None:
    assert number.currency(12.34) == "$12.34"
    assert number.currency(-12.34) == "-$12.34"
    assert number.currency(1234.5, currency="eur") == "€1,234.50"
    assert number.currency(1234.5, currency="GBP") == "£1,234.50"
    assert number.currency(1234, currency="JPY", precision=0) == "¥1,234"
    assert number.currency(1234.5, currency="INR") == "₹1,234.50"
    assert number.currency(-12.34, currency="CAD") == "-CA$12.34"
    assert number.currency(12.34, currency="AUD") == "A$12.34"
    assert number.currency(12.34, currency="xyz") == "XYZ 12.34"
    assert number.currency(-12.34, currency="xyz") == "-XYZ 12.34"
    assert number.currency(-0.001, currency="USD", precision=2) == "$0.00"

    assert number.cents(1234, currency="USD") == "$12.34"
    assert number.cents(-500) == "-$5.00"
    assert number.cents(1, currency="eur") == "€0.01"
    assert number.cents(0, currency="USD") == "$0.00"
    assert number.cents(199950, currency="chf") == "CHF 1,999.50"
    assert number.cents(-199950, currency="chf") == "-CHF 1,999.50"

    with pytest.raises(TypeError, match="amount_cents"):
        number.cents(True)


def test_number_file_size() -> None:
    assert number.file_size(0) == "0 B"
    assert number.file_size(512) == "512 B"
    assert number.file_size(1023) == "1,023 B"
    assert number.file_size(1023.9) == "1 KB"
    assert number.file_size(1024) == "1 KB"
    assert number.file_size(1536) == "2 KB"
    assert number.file_size(1536, precision=1) == "1.5 KB"
    assert number.file_size(1536, max_precision=1) == "1.5 KB"
    assert number.file_size(1024, max_precision=1) == "1 KB"
    assert number.file_size(-1536, precision=1) == "-1.5 KB"
    assert number.file_size(1024**2) == "1 MB"
    assert number.file_size(1024**3) == "1 GB"
    assert number.file_size(1024**4) == "1 TB"
    assert number.file_size(1024**5) == "1 PB"
    assert number.file_size(1024**6) == "1,024 PB"


def test_number_abbreviate_and_percentage() -> None:
    assert number.abbreviate(950) == "950"
    assert number.abbreviate(999) == "999"
    assert number.abbreviate(999_999) == "1M"
    assert number.abbreviate(1_000) == "1K"
    assert number.abbreviate(1_250_000, precision=1) == "1.3M"
    assert number.abbreviate(1_250_000, max_precision=1) == "1.3M"
    assert number.abbreviate(2_000_000, max_precision=2) == "2M"
    assert number.abbreviate(-1_500, precision=1) == "-1.5K"
    assert number.abbreviate(3_000_000_000) == "3B"
    assert number.abbreviate(4_000_000_000_000) == "4T"
    assert number.abbreviate(Decimal("1500"), precision=1) == "1.5K"

    assert number.percentage(87.25) == "87%"
    assert number.percentage(87.25, precision=1) == "87.3%"
    assert number.percentage(87.0, max_precision=2) == "87%"
    assert number.percentage(87.25, max_precision=2) == "87.25%"


def test_number_ordinal_and_clamp() -> None:
    assert number.ordinal(0) == "0th"
    assert number.ordinal(1) == "1st"
    assert number.ordinal(2) == "2nd"
    assert number.ordinal(3) == "3rd"
    assert number.ordinal(4) == "4th"
    assert number.ordinal(11) == "11th"
    assert number.ordinal(12) == "12th"
    assert number.ordinal(13) == "13th"
    assert number.ordinal(21) == "21st"
    assert number.ordinal(22) == "22nd"
    assert number.ordinal(23) == "23rd"
    assert number.ordinal(111) == "111th"
    assert number.ordinal(112) == "112th"
    assert number.ordinal(113) == "113th"
    assert number.ordinal(-1) == "-1st"
    assert number.ordinal(-2) == "-2nd"
    assert number.ordinal(-11) == "-11th"
    assert number.ordinal(-23) == "-23rd"
    with pytest.raises(TypeError, match="ordinal"):
        number.ordinal(False)

    assert number.clamp(5, 1, 10) == 5
    assert number.clamp(-3, 1, 10) == 1
    assert number.clamp(42, 1, 10) == 10
    assert number.clamp(1.5, 2.0, 3.0) == 2.0
    assert number.clamp(Decimal("5.5"), Decimal("0"), Decimal("5.0")) == Decimal("5.0")
    with pytest.raises(ValueError, match="min_val"):
        number.clamp(5, 10, 1)


# ---------------------------------------------------------------------------
# karu.numeric
# ---------------------------------------------------------------------------


def test_numeric_parse_and_rejections() -> None:
    assert numeric.Decimal is Decimal
    assert numeric.parse(42) == Decimal("42")
    assert numeric.parse("19.90") == Decimal("19.90")
    assert str(numeric.parse("19.90")) == "19.90"
    assert numeric.parse("  -0.5  ") == Decimal("-0.5")
    assert numeric.parse(0.1) == Decimal("0.1")
    assert numeric.parse(Decimal("3.14")) == Decimal("3.14")

    for bad in (
        True,
        False,
        "",
        "   ",
        "abc",
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ):
        with pytest.raises(ValueError):
            numeric.parse(bad)  # type: ignore[arg-type]


def test_numeric_from_int_quantize_zero_from_db_to_json_str() -> None:
    assert numeric.from_int(1234, scale=2) == Decimal("12.34")
    assert str(numeric.from_int(1200, scale=2)) == "12.00"
    assert str(numeric.from_int(-5, scale=2)) == "-0.05"
    assert numeric.from_int(7) == Decimal("7")
    with pytest.raises(ValueError):
        numeric.from_int(True)
    with pytest.raises(ValueError):
        numeric.from_int(100, scale=-1)

    assert str(numeric.quantize(Decimal("1.005"), places=2)) == "1.01"
    assert str(numeric.quantize(Decimal("2.5"), places=0, rounding=ROUND_HALF_EVEN)) == "2"
    assert str(numeric.quantize(Decimal("3.5"), places=0, rounding=ROUND_HALF_EVEN)) == "4"
    with pytest.raises(ValueError):
        numeric.quantize(Decimal("NaN"))
    with pytest.raises(ValueError):
        numeric.quantize(Decimal("1.23"), places=-1)

    assert numeric.zero() == Decimal("0")

    assert numeric.from_db(None) is None
    assert numeric.from_db(Decimal("9.99")) == Decimal("9.99")
    assert numeric.from_db("9.99") == Decimal("9.99")
    assert numeric.from_db(42) == Decimal("42")
    assert numeric.from_db(0.1) == Decimal("0.1")
    with pytest.raises(TypeError):
        numeric.from_db(True)
    with pytest.raises(TypeError):
        numeric.from_db(object())
    with pytest.raises(ValueError):
        numeric.from_db(Decimal("Infinity"))

    assert numeric.to_json_str(Decimal("12.30")) == "12.30"
    assert numeric.to_json_str(Decimal("1e-7")) == "0.0000001"
    with pytest.raises(ValueError):
        numeric.to_json_str(Decimal("NaN"))


# ---------------------------------------------------------------------------
# karu._internal.json Decimal handling
# ---------------------------------------------------------------------------


def test_json_decimal_exact_string_nonfinite_and_hidden() -> None:
    class _HiddenDecimal(Decimal):
        __karu_hidden__ = True

    class _SecretDecimal(Decimal):
        __karu_refuse_json__ = True

    payload = {
        "amount": Decimal("12.30"),
        "tiny": Decimal("1e-7"),
        "float_free": numeric.parse(0.1) + numeric.parse(0.2),
        "hidden": _HiddenDecimal("99.99"),
    }
    assert decode_json(encode_json(payload)) == {
        "amount": "12.30",
        "tiny": "0.0000001",
        "float_free": "0.3",
    }

    not_finite = {"a": Decimal("NaN"), "b": Decimal("-Infinity")}
    assert decode_json(encode_client_json(not_finite)) == {"a": None, "b": None}
    assert decode_json(encode_json(not_finite))["b"] == float("-inf")
    with pytest.raises(TypeError, match="secret"):
        encode_json({"bad": _SecretDecimal("42.00")})


# ---------------------------------------------------------------------------
# karu.event
# ---------------------------------------------------------------------------


class _FakeTx:
    def __init__(self) -> None:
        self._callbacks: list[Callable[[], Awaitable[Any] | Any]] = []

    def after_commit(self, fn: Callable[[], Awaitable[Any] | Any]) -> None:
        self._callbacks.append(fn)

    async def commit(self) -> None:
        pending = self._callbacks
        self._callbacks = []
        for cb in pending:
            result = cb()
            if inspect.isawaitable(result):
                await result

    def rollback(self) -> None:
        self._callbacks.clear()


@dataclass
class _BaseEvent:
    name: str


@dataclass
class _OrderCreated(_BaseEvent):
    total: Decimal


@dataclass
class _OtherEvent:
    value: int


async def test_dispatcher_sync_async_mro_and_order() -> None:
    dispatcher = Dispatcher()
    log: list[str] = []

    def on_base(ev: _BaseEvent) -> None:
        log.append(f"base:{ev.name}")

    async def on_order(ev: _OrderCreated) -> None:
        log.append(f"order:{ev.name}:{ev.total}")

    dispatcher.listen(_BaseEvent, on_base)
    dispatcher.listen(_OrderCreated, on_order)

    assert dispatcher.has_listeners(_OrderCreated) is True
    assert dispatcher.has_listeners(_BaseEvent) is True
    assert dispatcher.has_listeners(_OtherEvent) is False
    assert len(dispatcher.registrations()) == 2
    assert isinstance(dispatcher.registrations()[0], ListenerRegistration)

    await dispatcher.dispatch(_OrderCreated(name="a1", total=Decimal("10.00")))
    assert log == ["base:a1", "order:a1:10.00"]


async def test_dispatcher_nested_muted_and_instance_isolation() -> None:
    d1 = Dispatcher()
    d2 = Dispatcher()
    seen1: list[str] = []
    seen2: list[str] = []

    d1.listen(_BaseEvent, lambda ev: seen1.append(ev.name))
    d1.listen(_OtherEvent, lambda ev: seen1.append(str(ev.value)))
    d2.listen(_BaseEvent, lambda ev: seen2.append(ev.name))

    with d1.muted(_BaseEvent):
        assert d1.is_muted(_OrderCreated) is True
        assert d1.is_muted(_OtherEvent) is False
        assert d2.is_muted(_OrderCreated) is False

        await d1.dispatch(_OrderCreated(name="muted", total=Decimal("1")))
        await d1.dispatch(_OtherEvent(value=7))
        await d2.dispatch(_OrderCreated(name="allowed", total=Decimal("1")))

        with d1.muted():
            assert d1.is_muted(_OtherEvent) is True
            await d1.dispatch(_OtherEvent(value=99))

        assert d1.is_muted(_OtherEvent) is False
        assert d1.is_muted(_BaseEvent) is True
        await d1.dispatch(_OtherEvent(value=8))

    assert d1.is_muted(_BaseEvent) is False
    await d1.dispatch(_OrderCreated(name="after", total=Decimal("2")))

    assert seen1 == ["7", "8", "after"]
    assert seen2 == ["allowed"]


async def test_dispatcher_after_commit_vs_at_dispatch() -> None:
    dispatcher = Dispatcher()
    log: list[str] = []

    def immediate(ev: _BaseEvent) -> None:
        log.append(f"immediate:{ev.name}")

    async def deferred(ev: _BaseEvent) -> None:
        log.append(f"deferred:{ev.name}")

    dispatcher.listen_at_dispatch(_BaseEvent, immediate)
    dispatcher.listen_after_commit(_BaseEvent, deferred)

    # Outside a transaction: both run immediately at dispatch time.
    await dispatcher.dispatch(_BaseEvent(name="no-tx"))
    assert log == ["immediate:no-tx", "deferred:no-tx"]
    log.clear()

    # Inside a committed transaction: after_commit waits until commit().
    tx_commit = _FakeTx()
    token = bind_tx(tx_commit)
    try:
        await dispatcher.dispatch(_BaseEvent(name="commit"))
        assert log == ["immediate:commit"]
    finally:
        reset_tx(token)
    await tx_commit.commit()
    assert log == ["immediate:commit", "deferred:commit"]
    log.clear()

    # Inside a rolled-back transaction: after_commit listener is discarded.
    tx_rollback = _FakeTx()
    token = bind_tx(tx_rollback)
    try:
        await dispatcher.dispatch(_BaseEvent(name="rollback"))
        assert log == ["immediate:rollback"]
    finally:
        reset_tx(token)
    tx_rollback.rollback()
    assert log == ["immediate:rollback"]


async def test_event_module_helpers_delegate_to_active_app() -> None:
    class _FakeApp:
        def __init__(self) -> None:
            self.events = Dispatcher()

    with pytest.raises(ScopeError):
        event.has_listeners(_BaseEvent)

    app = _FakeApp()
    seen: list[str] = []
    app.events.listen(_BaseEvent, lambda ev: seen.append(ev.name))

    async with enter_unit(app):
        assert event.has_listeners(_BaseEvent) is True
        await event.dispatch(_BaseEvent(name="live"))
        with event.muted(_BaseEvent):
            await event.dispatch(_BaseEvent(name="suppressed"))
        await event.dispatch(_BaseEvent(name="resumed"))

    assert seen == ["live", "resumed"]
