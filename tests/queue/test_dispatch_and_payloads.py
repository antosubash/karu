"""Dispatching jobs inline, in chains and in batches, and rebuilding their arguments."""

from __future__ import annotations

import enum
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, TypedDict

import pytest
from pydantic import (
    MISSING,
    Base64Bytes,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    Json,
    PlainSerializer,
    RootModel,
    SecretStr,
    computed_field,
    field_serializer,
    model_serializer,
)

from karu import App, Options, StartupError
from karu._internal.payload import from_payload, to_payload
from karu.cache import CacheManager, MemoryStore
from karu.config import read_testing_env
from karu.queue import (
    JobEnvelope,
    JobReleasedError,
    MemoryDriver,
    QueueManager,
    RedisQueueConnection,
    UnknownJobError,
    Worker,
    job,
)

if TYPE_CHECKING:
    from collections import OrderedDict
    from collections import UserString as OnlyForTypeCheckers

ran: list[Any] = []


@pytest.fixture(autouse=True)
def _clear() -> None:
    ran.clear()


@job(tries=3, backoff=0.0)
@dataclass
class Step:
    name: str
    fail: bool = False

    async def handle(self) -> None:
        ran.append(self.name)
        if self.fail:
            raise RuntimeError(f"{self.name} failed")


@job(unique=True)
@dataclass
class UniqueStep(Step):
    def unique_id(self) -> str:
        return "1"


@job(unique=True)
@dataclass
class OtherUniqueStep(Step):
    def unique_id(self) -> str:
        return "1"


@job
@dataclass
class Releasing:
    async def handle(self) -> None:
        raise JobReleasedError(5.0, "busy")


@job
def on_failure(envelope: JobEnvelope, error: Exception) -> None:
    ran.append((envelope.job_name.rpartition(".")[2], str(error)))


def manager(driver: Any = None) -> QueueManager:
    drivers = {"main": driver} if driver is not None else None
    mgr = QueueManager(drivers, default="main", cache=CacheManager({"default": MemoryStore()}))
    for each in (Step, UniqueStep, OtherUniqueStep, Releasing, on_failure):
        mgr.register_job(each)
    return mgr


async def test_a_failing_step_of_a_sync_chain_runs_once() -> None:
    mgr = manager()
    await mgr.chain([Step("a"), Step("b", fail=True), Step("c")]).dispatch()
    assert ran == ["a", "b"]


async def test_sync_bulk_runs_every_job_before_it_raises() -> None:
    with pytest.raises(RuntimeError, match="a failed"):
        await manager().bulk([Step("a", fail=True), Step("b"), Step("c", fail=True)])
    assert ran == ["a", "b", "c"]


async def test_a_sync_batch_that_allows_failures_finishes() -> None:
    mgr = manager()
    batch = await mgr.batch([Step("a", fail=True), Step("b")], allow_failures=True).dispatch()
    assert ran == ["a", "b"]
    stored = await mgr.batches.find(batch.id)
    assert stored is not None
    assert (stored.pending_jobs, stored.failed_jobs) == (0, 1)


async def test_a_sync_job_that_releases_itself_fails_its_batch_quietly() -> None:
    mgr = manager()
    batch = await mgr.batch([Releasing()], allow_failures=True).dispatch()
    stored = await mgr.batches.find(batch.id)
    assert stored is not None
    assert (stored.pending_jobs, stored.failed_jobs) == (0, 1)
    assert await mgr.dispatch(Releasing()) is not None


async def test_unique_ids_belong_to_one_kind_of_job() -> None:
    mgr = manager(MemoryDriver())
    assert await mgr.dispatch(UniqueStep("a")) is not None
    assert await mgr.dispatch(OtherUniqueStep("b")) is not None
    assert await mgr.dispatch(UniqueStep("c")) is None


async def test_a_chain_that_a_unique_lock_stops_runs_its_catch_callback() -> None:
    mgr = manager(MemoryDriver())
    await mgr.chain([Step("a"), UniqueStep("b")], catch_fn=on_failure).dispatch()
    await mgr.dispatch(UniqueStep("held"), delay=60)
    await Worker(mgr, stop_when_empty=True).run()
    assert ran[0] == "a"
    [(name, error)] = ran[1:]
    assert name == "UniqueStep"
    assert "already queued" in error


# --- arguments -----------------------------------------------------------------------------


class Colour(enum.Enum):
    RED = "red"


class Address(BaseModel):
    city: str


@dataclass
class Line:
    sku: str
    price: Decimal


@job
@dataclass
class Typed:
    at: datetime
    day: date
    ident: uuid.UUID
    colour: Colour
    address: Address
    lines: list[Line]
    path: Path | None = None
    odd: OrderedDict[str, int] | None = None

    async def handle(self) -> None:
        ran.append(self)


@job
class ModelJob(BaseModel):
    user_id: int = Field(alias="userId")
    hidden: int = Field(exclude=True)

    async def handle(self) -> None:
        ran.append((self.user_id, self.hidden))


class Aliased(BaseModel):
    user_id: int = Field(alias="userId")


@job
def takes_model(model: Aliased) -> None:
    ran.append(model)


@job
class Stateless:
    __slots__ = ()

    async def handle(self) -> None:
        ran.append("stateless")


@job
def iterates(ids: Iterable[int]) -> None:
    ran.append((list(ids), list(ids)))


@job
def typed_function(at: datetime, tags: tuple[str, ...], untyped=None) -> None:
    ran.append((at, tags, untyped))


async def test_arguments_come_back_as_their_declared_types() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(Typed)
    mgr.register_job(typed_function)
    now = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    sent = Typed(
        now, now.date(), uuid.uuid4(), Colour.RED, Address(city="Graz"),
        [Line("x", Decimal("1.10"))], Path("/srv/x"),
    )  # fmt: skip
    await mgr.dispatch(sent)
    await mgr.dispatch(typed_function(now, ("a", "b"), untyped=[1]))
    await Worker(mgr, stop_when_empty=True).run()
    assert ran == [sent, (now, ("a", "b"), [1])]


async def test_a_stored_argument_that_does_not_fit_its_annotation_is_kept() -> None:
    driver = MemoryDriver()
    mgr = manager(driver)
    value: Any = {"not": "a string"}
    with pytest.raises(TypeError, match="name: expected str"):
        await mgr.dispatch(Step(value))
    # A job that an older version stored still arrives, as plain JSON.
    envelope, _ = mgr._build_envelope(Step("x"))
    await driver.push(replace(envelope, payload={**envelope.payload, "name": value}))
    await Worker(mgr, once=True).run()
    assert ran == [value]


async def test_an_iterable_argument_can_be_read_more_than_once() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(iterates)
    await mgr.dispatch(iterates([1, 2]))
    await Worker(mgr, once=True).run()
    assert ran == [([1, 2], [1, 2])]


async def test_pydantic_aliases_and_excluded_fields_survive_the_queue() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(ModelJob)
    mgr.register_job(takes_model)
    await mgr.dispatch(ModelJob(userId=3, hidden=5))
    await mgr.dispatch(takes_model(Aliased(userId=4)))
    await Worker(mgr, stop_when_empty=True).run()
    assert ran == [(3, 5), Aliased(userId=4)]


async def test_a_job_without_any_state_can_be_queued() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(Stateless)
    await mgr.dispatch(Stateless())
    await Worker(mgr, once=True).run()
    assert ran == ["stateless"]


def test_a_payload_that_is_never_rebuilt_may_have_computed_fields() -> None:
    @dataclass
    class Shipped:
        order: int
        label: str = field(init=False)

        def __post_init__(self) -> None:
            self.label = f"#{self.order}"

    assert to_payload(Shipped(7)) == {"order": 7}
    assert to_payload(Shipped(7), computed=True) == {"order": 7, "label": "#7"}


def test_events_leave_out_excluded_fields_and_broadcasts_follow_the_models_aliases() -> None:
    class Placed(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        user_id: int = Field(alias="userId")
        token: str = Field(default="", exclude=True)

    event = Placed(userId=1, token="secret")
    assert to_payload(event) == {"user_id": 1}
    assert to_payload(event, computed=True) == {"userId": 1}


def test_a_job_models_values_are_stored_as_they_are() -> None:
    class Charge(BaseModel):
        price: Decimal
        wait: timedelta
        tags: set[str]
        note: str | MISSING = MISSING

        @field_serializer("price")
        def _show(self, value: Decimal) -> str:
            return f"{value} EUR"

    charge = Charge(price=Decimal("1.24"), wait=timedelta(seconds=5), tags={"a"})
    assert from_payload(Charge, to_payload(charge, excluded=True)) == charge


def test_pydantic_secrets_are_refused_instead_of_masked() -> None:
    class Sync(BaseModel):
        token: SecretStr

    sync = Sync(token=SecretStr("s3cret"))
    for value in (sync, {"items": [sync]}, {"token": sync.token}):
        with pytest.raises(TypeError, match="mask a secret"):
            to_payload(value)


class Color(enum.Enum):
    RED = "red"


class Nested(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = Field(alias="kind")
    kind: str = Field(alias="category")
    counts: dict[Color, int]
    data: Base64Bytes
    path: Annotated[complex, PlainSerializer(str), BeforeValidator(lambda raw: complex(raw))]
    names: RootModel[list[str]]
    note: str = Field(default="", exclude=True)
    card: SecretStr | None = Field(default=None, exclude=True)

    @computed_field
    def total(self) -> int:
        return sum(self.counts.values())


@job
@dataclass
class HoldsNested:
    items: list[Nested]
    counts: dict[Color, int]

    async def handle(self) -> None:
        ran.append((self.items, self.counts))


@job
def takes_nested(nested: Nested) -> None:
    ran.append(nested)


async def test_pydantic_models_and_enum_keys_are_rebuilt_as_they_were() -> None:
    nested = Nested(
        kind="a",
        category="b",
        counts={Color.RED: 1},
        data=b"YWI=",
        path=1j,
        names=RootModel[list[str]](["n"]),
        note="kept",
    )
    mgr = manager(MemoryDriver())
    mgr.register_job(HoldsNested)
    mgr.register_job(takes_nested)
    await mgr.dispatch(HoldsNested([nested], {Color.RED: 2}))
    await mgr.dispatch(takes_nested(nested))
    await Worker(mgr, stop_when_empty=True).run()
    assert ran == [([nested], {Color.RED: 2}), nested]
    # A queued event leaves out excluded fields, so a secret in one of them does no harm.
    with_card = nested.model_copy(update={"card": SecretStr("s3cret")})
    assert from_payload(Nested, to_payload(with_card)) == nested.model_copy(update={"note": ""})


@dataclass
class HasTypeOnlyField:
    a: int
    other: OnlyForTypeCheckers | None = None


@job
def takes_unusual(odd: HasTypeOnlyField) -> None:
    ran.append(odd)


async def test_types_that_cannot_be_rebuilt_whole_arrive_as_dicts() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(takes_unusual)
    await mgr.dispatch(takes_unusual(HasTypeOnlyField(1)))
    await Worker(mgr, once=True).run()
    assert ran == [{"a": 1, "other": None}]


async def test_a_sync_batch_records_an_error_outside_the_jobs_body() -> None:
    async def broken(event: Any) -> None:
        raise RuntimeError("listener broke")

    mgr = QueueManager()
    mgr.register_job(Step)
    mgr.emit_event = broken
    batch = await mgr.batch([Step("a"), Step("b")], allow_failures=True).dispatch()
    stored = await mgr.batches.find(batch.id)
    assert stored is not None
    assert (stored.pending_jobs, stored.failed_jobs) == (0, 2)


def test_a_model_serializer_does_not_hide_a_secret() -> None:
    class Login(BaseModel):
        token: SecretStr

        @model_serializer(mode="wrap")
        def _dump(self, handler: Any) -> Any:
            return handler(self)

    with pytest.raises(TypeError, match="mask a secret"):
        to_payload(Login(token=SecretStr("s3cret")))


def test_a_job_keeps_excluded_fields_of_a_model_in_a_slotted_dataclass() -> None:
    class Inner(BaseModel):
        number: int = Field(exclude=True)

    @dataclass(slots=True)
    class Item:
        inner: Inner

    class Order(BaseModel):
        item: Item

    order = Order(item=Item(Inner(number=7)))
    assert to_payload(order, excluded=True) == {"item": {"inner": {"number": 7}}}


class Encoded(BaseModel):
    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")
    maybe: Base64Bytes | None
    parsed: Json[list[int]]
    raw: bytes


@pytest.mark.parametrize("excluded", [True, False])
def test_encoded_model_fields_are_decoded_once(excluded: bool) -> None:
    encoded = Encoded.model_validate({"maybe": b"WVdKalpBPT0=", "parsed": "[1]", "raw": b"abcd"})
    assert from_payload(Encoded, to_payload(encoded, excluded=excluded)) == encoded


class Webhook(TypedDict):
    id: int


@job
def takes_loose_types(hook: Webhook, hooks: list[Webhook], names: Iterable[str]) -> None:
    ran.append((hook, hooks, names))


async def test_loose_types_keep_what_they_do_not_declare() -> None:
    mgr = manager(MemoryDriver())
    mgr.register_job(takes_loose_types)
    hook: Any = {"id": 1, "extra": 2}
    await mgr.dispatch(takes_loose_types(hook, [hook], "abc"))
    await Worker(mgr, once=True).run()
    assert ran == [(hook, [hook], "abc")]


def test_a_named_tuple_is_refused_as_an_event() -> None:
    class Placed(NamedTuple):
        order: int = 0

    with pytest.raises(TypeError, match="make it a dataclass"):
        to_payload(Placed(7))


async def test_a_function_jobs_handle_can_be_awaited() -> None:
    @job
    def double(number: int) -> int:
        return number * 2

    assert await double(4).handle() == 8


# --- queued listeners ----------------------------------------------------------------------


@dataclass
class OrderPlaced:
    order: int


@dataclass
class GiftOrderPlaced(OrderPlaced):
    note: str


async def on_order(event: OrderPlaced) -> None:
    ran.append(event)


def _app(env: dict[str, str], *, configure: Any = None) -> App:
    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory", **env}),
            configure=configure,
            register=lambda r: r.listen(OrderPlaced, on_order, queued=True),
            jobs=(Step,),
        )
    )


async def test_a_queued_listener_gets_the_subclass_that_was_dispatched() -> None:
    app = _app({})
    async with app:
        await app.events.dispatch(GiftOrderPlaced(1, "hi"))
        await app.events.dispatch(OrderPlaced(2))
        await Worker(app.queue, stop_when_empty=True).run()
    assert ran == [GiftOrderPlaced(1, "hi"), OrderPlaced(2)]


async def test_a_queued_generic_event_does_not_need_its_parameters_on_the_worker() -> None:
    class Changed[T](BaseModel):
        value: T

    def on_change(event: Changed[Any]) -> None:
        ran.append((type(event), event.value))

    def register(r: Any) -> None:
        r.listen(Changed, on_change, queued=True)

    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"}), register=register))
    async with app:
        await app.events.dispatch(Changed[int](value=1))
        await Worker(app.queue, stop_when_empty=True).run()
    assert ran == [(Changed, 1)]


async def test_a_queued_listener_refuses_a_class_that_is_no_subclass() -> None:
    from karu.event.queued import QueuedEventJob
    from karu.queue import execute_envelope

    app = _app({})
    async with app:
        name = app.events.registrations()[0]
        envelope, _ = app.queue._build_envelope(
            QueuedEventJob(f"{name.name}", {"order": 1}, event_type="builtins.dict")
        )
        with pytest.raises(UnknownJobError):
            await execute_envelope(app.queue, envelope, rethrow=True)


def test_a_queued_listeners_timeout_must_be_finite() -> None:
    def register(r: Any) -> None:
        r.listen(OrderPlaced, on_order, queued=True, timeout=float("inf"))

    with pytest.raises(StartupError, match="timeout must be positive and finite"):
        App(Options(env=read_testing_env(), register=register))


# --- settings ------------------------------------------------------------------------------


async def test_jobs_follow_the_default_queue_and_timeout_settings() -> None:
    app = _app(
        {},
        configure=lambda cfg, _: replace(
            cfg, queue=replace(cfg.queue, default_queue="work", timeout=7.0)
        ),
    )
    async with app:
        envelope = await app.queue.dispatch(Step("a"))
        assert envelope is not None
        assert (envelope.queue, envelope.timeout) == ("work", 7.0)


@pytest.mark.parametrize(
    ("field_name", "match"), [("timeout", "QUEUE_TIMEOUT"), ("retry_after", "QUEUE_RETRY_AFTER")]
)
def test_queue_seconds_must_be_positive(field_name: str, match: str) -> None:
    with pytest.raises(StartupError, match=match):
        _app(
            {},
            configure=lambda cfg, _: replace(cfg, queue=replace(cfg.queue, **{field_name: 0.0})),
        )


def test_job_timeouts_and_connection_reservations_must_be_positive() -> None:
    with pytest.raises(ValueError, match="timeout must be positive"):
        job(timeout=0)(Step)
    assert RedisQueueConnection(retry_after=0).problems("audit")
    assert RedisQueueConnection(retry_after=5).problems("audit") == []


async def test_top_level_queue_dispatch_helpers() -> None:
    from karu import ScopeError, queue

    with pytest.raises(ScopeError, match=r"karu\.queue\.dispatch"):
        await queue.dispatch(Step("outside"))

    app = _app({"QUEUE_DRIVER": "memory"})
    async with app, app.scope():
        envelope = await queue.dispatch(Step("via-top-level"), queue="emails")
        assert envelope is not None
        assert envelope.queue == "emails"
        assert envelope.payload["name"] == "via-top-level"
        await queue.dispatch_sync(Step("via-sync"))
        assert ran == ["via-sync"]
