"""Adding the app's records and changing them."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from html import unescape
from typing import Any, Self
from uuid import UUID

import pytest
import sqlalchemy as sa
from admin_app import Base, Browser, User, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, undefer

from karu_admin import AdminPackage, Resource, anyone
from karu_admin.resources import sections_of

NEW, EDIT = "/admin/data/events/new", "/admin/data/events/edit/1"
MINIMAL = {"title": "Picnic", "seats": "5", "level": "1", "room": "small"}
CODE = "0190d1c5-7b7a-7000-8000-000000000001"


class Level(Enum):
    LOW = 1
    HIGH = 2


class Event(orm.Timestamps, orm.SoftDeletes, Base):
    """Has a column of every kind."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str] = mapped_column(sa.String(20))
    notes: Mapped[str] = mapped_column(sa.Text, default="")
    seats: Mapped[int] = mapped_column(sa.SmallInteger)
    price: Mapped[Decimal | None] = mapped_column(orm.Numeric(6, 2), default=None)
    ratio: Mapped[float | None] = mapped_column(default=None)
    open: Mapped[bool] = mapped_column(default=True)
    sure: Mapped[bool | None] = mapped_column(default=None)
    level: Mapped[Level]
    room: Mapped[str] = mapped_column(sa.Enum("small", "big", native_enum=False))
    day: Mapped[date | None] = mapped_column(default=None)
    at: Mapped[time | None] = mapped_column(default=None)
    starts_at: Mapped[datetime | None] = mapped_column(default=None)
    code: Mapped[UUID | None] = mapped_column(default=None)
    tags: Mapped[Any] = mapped_column(orm.Json, nullable=True, default=None)
    host_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), default=None)
    door_code: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
    api_token: Mapped[str | None] = mapped_column(default=None)
    host: Mapped[User | None] = relationship(init=False)


class Word(Base):
    """Has a key that people choose."""

    __tablename__ = "words"

    word: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    meaning: Mapped[str]


class PlainBase(DeclarativeBase):
    """For models without Karu's constructor."""


class Plain(PlainBase):
    __tablename__ = "plains"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    size: Mapped[int] = mapped_column(default=3)
    double: Mapped[int] = mapped_column(sa.Computed("size * 2"))
    created_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())


class Closed(Base):
    """Can't be made without its secret."""

    __tablename__ = "closed"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    secret: Mapped[str] = mapped_column(info=orm.HIDDEN)


def _define_events(t: Blueprint) -> None:
    t.id()
    t.string("title", 20).unique()
    t.text("notes")
    t.small_integer("seats")
    t.decimal("price", 6, 2).nullable()
    t.float_("ratio").nullable()
    t.boolean("open")
    t.boolean("sure").nullable()
    t.integer("level")
    t.string("room")
    t.date("day").nullable()
    t.time("at").nullable()
    t.timestamp_tz("starts_at").nullable()
    t.uuid("code").nullable()
    t.json("tags").nullable()
    t.foreign_id("host_id").nullable().constrained("users")
    t.string("door_code").nullable()
    t.string("api_token").nullable()
    t.timestamps_tz()
    t.soft_deletes_tz()


def _define_words(t: Blueprint) -> None:
    t.string("word", 20).primary()
    t.string("meaning")


async def _create_tables(schema: Schema) -> None:
    await schema.create("events", _define_events)
    await schema.create("words", _define_words)
    await schema.create("boxes", _define_boxes)


TABLES = Migration(name="m5_create_events", up=_create_tables)
OPEN: dict[str, Any] = {"can_create": anyone, "can_edit": anyone}


@asynccontextmanager
async def _open(url: str, *resources: Resource[Any], **settings: str) -> AsyncGenerator[Browser]:
    panel = AdminPackage(resources=resources, can_enter=anyone)
    options = app_options(panel, TABLES, DB_URL=url, **settings)
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.acting_as(ada)
        with client.without_csrf():
            yield client


async def _event() -> Event:
    async with db.session() as session:
        return (await session.scalars(sa.select(Event).order_by(Event.id.desc()))).first() or Event(
            title="none", seats=0, level=Level.LOW, room="small"
        )


def _values(page: Any) -> dict[str, str]:
    """Return what the browser would send if nobody touched the form."""
    inputs = r'<input (?:id="field-\w+"|type="hidden") name="(\w+)"[^>]*value="([^"]*)"'
    found = dict(re.findall(inputs, page.text))
    areas = re.findall(r'<textarea id="field-\w+" name="(\w+)"[^>]*>\n([^<]*)<', page.text)
    found |= {name: "\r\n".join(text.splitlines()) for name, text in areas}
    for name, body in re.findall(
        r'<select id="field-\w+" name="(\w+)".*?>(.*?)</select>', page.text, re.S
    ):
        chosen = re.search(r'value="([^"]*)" selected', body)
        found[name] = chosen[1] if chosen else ""
    # Browsers leave out seconds that are zero.
    found = {name: re.sub(r"(\d\d:\d\d):00$", r"\1", text) for name, text in found.items()}
    return {name: unescape(text) for name, text in found.items()}


async def _save(client: Browser, url: str, **changed: str) -> Any:
    """Open the form, type into it and press the button."""
    return await client.post(url, data=_values(await client.get(url)) | changed)


async def test_a_record_is_added(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN), Resource(User)) as client:
        (await client.get("/admin/data/events")).assert_see(f'href="{NEW}"')
        page = (await client.get(NEW)).assert_ok().assert_see('name="_token"')
        page.assert_dont_see("door_code").assert_dont_see("api_token")
        page.assert_dont_see('name="id"').assert_dont_see('name="created_at"')
        sent = _values(page)
        assert sent["open"] == "true"
        assert sent["sure"] == ""
        sent |= {
            **MINIMAL,
            "notes": "One\r\nTwo",
            "price": "9.5",
            "ratio": "0.25",
            "open": "false",
            "sure": "true",
            "level": "2",
            "day": "2026-01-02",
            "at": "10:30",
            "starts_at": "2026-07-01T10:30",
            "code": CODE,
            "tags": '["a"]',
            "host_id": "1",
        }
        (await client.post(NEW, data=sent)).assert_redirect("/admin/data/events/show/1")
        event = await _event()
        assert (event.title, event.notes, event.seats) == ("Picnic", "One\nTwo", 5)
        assert (event.price, event.ratio) == (Decimal("9.50"), 0.25)
        assert (event.open, event.sure, event.level) == (False, True, Level.HIGH)
        assert (event.room, event.day, event.at) == ("small", date(2026, 1, 2), time(10, 30))
        assert event.starts_at == datetime(2026, 7, 1, 10, 30, tzinfo=UTC)
        assert (event.code, event.tags, event.host_id) == (UUID(CODE), ["a"], 1)
        (await client.get("/admin/data/events/show/1")).assert_see(f'href="{EDIT}"')


async def test_what_is_left_empty_gets_its_default(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN)) as client:
        (await client.post(NEW, data={**MINIMAL, "open": "", "notes": ""})).assert_redirect()
        event = await _event()
        assert (event.open, event.notes, event.price, event.tags) == (True, "", None, None)


@pytest.mark.parametrize(
    ("wrong", "said"),
    [
        ({"title": ""}, "The Title field is required"),
        ({"title": "x" * 21}, "at most 20 characters"),
        ({"seats": "40000"}, "less than or equal to 32767"),
        ({"seats": "many"}, "valid integer"),
        ({"price": "1.234"}, "no more than 2 decimal places"),
        ({"ratio": "inf"}, "finite number"),
        ({"level": "9"}, "Input should be"),
        ({"room": "huge"}, "Input should be"),
        ({"starts_at": "soon"}, "can't be read"),
        ({"starts_at": "9999-12-31T23:59-01:00"}, "can't be read"),
        ({"code": "x"}, "valid UUID"),
        ({"tags": "{"}, "can't be read"),
        ({"host_id": "7"}, "The selected"),
    ],
)
async def test_wrong_values_come_back_with_a_message(wrong: dict[str, str], said: str) -> None:
    panel = (Resource(Event, **OPEN), Resource(User))
    async with _open("sqlite+aiosqlite:///:memory:", *panel) as client:
        sent = {**MINIMAL, "notes": "Kept", **wrong}
        page = (await client.post(NEW, data=sent)).assert_status(422)
        page.assert_see_text(said).assert_see("Kept").assert_see('aria-invalid="true"')
        assert (await _event()).title == "none"


async def test_what_the_database_refuses_comes_back_too(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN)) as client:
        (await client.post(NEW, data=MINIMAL)).assert_redirect("/admin/data/events/show/1")
        other = {**MINIMAL, "title": "Party"}
        for sent, said in (
            (MINIMAL, "Another record already has one of these values"),
            ({**other, "host_id": "7"}, "refers to a record that doesn't exist"),
        ):
            page = (await client.post(NEW, data=sent)).assert_status(422)
            page.assert_see_text(said).assert_see(sent["title"])
        assert (await _event()).id == 1


async def test_saving_an_untouched_form_changes_nothing(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN), APP_TIMEZONE="Europe/Vienna") as client:
        moment = datetime(2026, 7, 1, 8, 30, 5, 123456, tzinfo=UTC)
        async with db.session() as session:
            session.add(
                Event(
                    title=" Picnic ",
                    notes="\nOne\nTwo ",
                    seats=5,
                    level=Level.HIGH,
                    room="big",
                    starts_at=moment,
                    tags={"b": [1, None], "a": "é"},
                    price=Decimal("1.50"),
                )
            )
        before = await _event()
        sent = _values((await client.get(EDIT)).assert_ok())
        assert sent["starts_at"] == "2026-07-01T10:30:05"
        (await client.post(EDIT, data=sent)).assert_redirect("/admin/data/events/show/1")
        after = await _event()
        for name in ("title", "notes", "starts_at", "tags", "price", "updated_at"):
            assert getattr(after, name) == getattr(before, name), name

        sent |= {"starts_at": "2026-07-01T11:00", "title": "Party"}
        (await client.post(EDIT, data=sent)).assert_redirect()
        after = await _event()
        assert after.starts_at == datetime(2026, 7, 1, 9, 0, tzinfo=UTC)
        assert after.title == "Party"


async def test_a_hidden_field_cannot_be_sent(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN)) as client:
        extra = {"door_code": "1", "api_token": "2", "id": "9", "created_at": "2020-01-01T00:00"}
        (await client.post(NEW, data={**MINIMAL, **extra})).assert_redirect()
        event = await _event()
        assert (event.door_code, event.api_token, event.id) == (None, None, 1)
        assert event.created_at.year > 2020


async def test_a_chosen_key_is_asked_once(database: str) -> None:
    async with _open(database, Resource(Word, **OPEN)) as client:
        done = await client.post("/admin/data/words/new", data={"word": "a/b", "meaning": "x"})
        done.assert_redirect("/admin/data/words/show/a%252Fb")
        page = await client.get("/admin/data/words/edit/a%252Fb")
        page.assert_ok().assert_dont_see('name="word"')
        sent = {"word": "c", "meaning": "y"}
        done = await client.post("/admin/data/words/edit/a%252Fb", data=sent)
        done.assert_redirect("/admin/data/words/show/a%252Fb")


async def test_nobody_may_change_anything_until_the_app_says_so(database: str) -> None:
    async def may_edit(user: User, event: Event) -> bool:
        return event.title != "Fixed"

    events = Resource(Event, can_edit=may_edit)
    async with _open(database, events, Resource(Word)) as client:
        async with db.session() as session:
            for title in ("Fixed", "Free"):
                session.add(Event(title=title, seats=1, level=Level.LOW, room="big"))
                await session.flush()
        (await client.get("/admin/data/events")).assert_dont_see(NEW)
        (await client.get(NEW)).assert_forbidden()
        (await client.post(NEW, data=MINIMAL)).assert_forbidden()
        (await client.get("/admin/data/words/new")).assert_forbidden()
        (await client.get("/admin/data/events/show/1")).assert_dont_see(EDIT)
        (await client.get(EDIT)).assert_forbidden()
        (await client.post(EDIT, data=MINIMAL)).assert_forbidden()
        (await client.get("/admin/data/events/edit/2")).assert_ok()
        async with db.session() as session:
            await session.delete(await session.get_one(Event, 2))
        (await client.get("/admin/data/events/edit/2")).assert_not_found()


class EventForm(BaseModel):
    title: str = Field(max_length=10)
    seats: int = 1
    level: Level = Level.LOW
    room: str = "small"

    @field_validator("title")
    @classmethod
    def _is_polite(cls, value: str) -> str:
        if "damn" in value:
            raise ValueError("Be polite.")
        return value.title()


async def test_an_app_can_bring_its_own_form(database: str) -> None:
    async with _open(database, Resource(Event, form=EventForm, **OPEN)) as client:
        page = (await client.get(NEW)).assert_ok().assert_dont_see('name="notes"')
        assert _values(page)["seats"] == "1"
        page = (await client.post(NEW, data={"title": "damn", "level": "1"})).assert_status(422)
        page.assert_see_text("Be polite.")
        sent = {"title": "tea", "seats": "2", "level": "2", "room": "big"}
        (await client.post(NEW, data=sent)).assert_redirect("/admin/data/events/show/1")
        event = await _event()
        assert (event.title, event.seats, event.level) == ("Tea", 2, Level.HIGH)


class Box(Base):
    """Has the columns that an app's form gets wrong most easily."""

    __tablename__ = "boxes"

    code: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    label: Mapped[str]
    size: Mapped[int]
    settings: Mapped[Any] = mapped_column(orm.Json)
    opened_at: Mapped[datetime | None] = mapped_column(default=None)
    weight: Mapped[Decimal | None] = mapped_column(default=None)
    story: Mapped[str | None] = mapped_column(sa.Text, deferred=True, default=None)
    slug: Mapped[str] = mapped_column(default="")


def _define_boxes(t: Blueprint) -> None:
    t.string("code", 20).primary()
    t.string("label")
    t.integer("size")
    t.json("settings")
    t.timestamp_tz("opened_at").nullable()
    t.decimal("weight", 14, 4).nullable()
    t.text("story").nullable()
    t.string("slug")


class BoxForm(BaseModel):
    code: str
    label: str
    size: int = Field(default=3, ge=1)
    settings: dict[str, int]
    opened_at: datetime | None = None
    slug: str = ""

    @model_validator(mode="after")
    def _set_slug(self) -> Self:
        self.slug = self.label.lower()
        return self


BOX = "/admin/data/boxes/edit/a"


@asynccontextmanager
async def _with_a_box(
    url: str, *, size: int = 5, **settings: Any
) -> AsyncGenerator[tuple[Browser, Callable[[], Awaitable[Box]]]]:
    async def read() -> Box:
        async with db.session() as session:
            query = sa.select(Box).options(undefer(Box.story))
            return (await session.scalars(query)).one()

    async with _open(url, Resource(Box, **OPEN, **settings), APP_TIMEZONE="Asia/Tokyo") as client:
        async with db.session() as session:
            opened = datetime(2026, 7, 1, tzinfo=UTC)
            session.add(Box(code="a", label="One", size=size, settings={"x": 1}, opened_at=opened))
        yield client, read


async def test_two_people_can_change_different_fields(database: str) -> None:
    async with _with_a_box(database) as (client, read):
        first = _values(await client.get(BOX))
        (await _save(client, BOX, size="9", opened_at="2026-07-03T09:00")).assert_redirect()
        (await client.post(BOX, data=first | {"label": "Two"})).assert_redirect()
        box = await read()
        assert (box.label, box.size) == ("Two", 9)
        assert box.opened_at == datetime(2026, 7, 3, tzinfo=UTC)


async def test_a_mistake_does_not_lose_what_was_typed(database: str) -> None:
    async with _with_a_box(database) as (client, read):
        story = "A long story. " * 1000
        page = await _save(client, BOX, story=story, label="Two", size="big")
        page.assert_status(422).assert_see(story.strip()).assert_see('value="big"')
        again = _values(page)
        (await client.post(BOX, data=again | {"size": "7"})).assert_redirect()
        box = await read()
        assert (box.label, box.size, box.story) == ("Two", 7, story.strip())


async def test_an_untouched_form_says_so(database: str) -> None:
    async with _with_a_box(database) as (client, _read):
        done = await _save(client, BOX)
        page = await client.get(done.assert_redirect().headers["location"])
        page.assert_see_text("Nothing was changed.").assert_dont_see("The record is saved.")


@pytest.mark.parametrize(
    ("wrong", "said"),
    [({"settings": "null"}, "This field can't be empty."), ({"settings": ""}, "can't be empty")],
)
async def test_json_null_is_not_a_value(database: str, wrong: dict[str, str], said: str) -> None:
    async with _with_a_box(database) as (client, read):
        (await _save(client, BOX, **wrong)).assert_status(422).assert_see_text(said)
        assert (await read()).settings == {"x": 1}


async def test_the_table_decides_how_many_digits_there_are(database: str) -> None:
    async with _with_a_box(database) as (client, read):
        (await _save(client, BOX, weight="1234567890.1234")).assert_redirect()
        assert (await read()).weight == Decimal("1234567890.1234")


async def test_a_value_that_only_the_type_refuses(database: str) -> None:
    async with _with_a_box(database) as (client, _read):
        page = await _save(client, BOX, weight="12345678901234567890.123456789")
        page.assert_status(422).assert_see_text("The database can't store one of these values.")


async def test_an_old_value_that_is_wrong_now_can_stay(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN)) as client:
        async with db.session() as session:
            session.add(Event(title="Old", seats=1, level=Level.LOW, room="big"))
            await session.flush()
            await session.execute(sa.text("UPDATE events SET room = 'big', title = ''"))
        (await _save(client, EDIT, seats="3")).assert_redirect("/admin/data/events/show/1")
        event = await _event()
        assert (event.title, event.seats) == ("", 3)


async def test_a_form_of_the_app_gets_real_values(database: str) -> None:
    async with _with_a_box(database, form=BoxForm) as (client, read):
        page = (await client.get(BOX)).assert_dont_see('name="code"')
        sent = _values(page)
        assert sent["opened_at"] == "2026-07-01T09:00"
        done = await client.post(
            BOX, data=sent | {"label": "Two", "opened_at": "2026-07-02T09:00", "code": "b"}
        )
        done.assert_redirect("/admin/data/boxes/show/a")
        box = await read()
        assert (box.code, box.label, box.slug) == ("a", "Two", "two")
        assert box.opened_at == datetime(2026, 7, 2, tzinfo=UTC)
        assert (box.settings, box.size) == ({"x": 1}, 5)

        new = {"code": "c", "label": "Three", "settings": '{"y": 2}', "size": "", "opened_at": ""}
        done = await client.post("/admin/data/boxes/new", data=new)
        done.assert_redirect("/admin/data/boxes/show/c")
        async with db.session() as session:
            made = await session.get_one(Box, "c")
            assert (made.size, made.settings, made.opened_at) == (3, {"y": 2}, None)


class Step(BaseModel):
    x: int


class StrictForm(BaseModel):
    """Is wrong about which fields can be empty, and wants the right types."""

    model_config = ConfigDict(strict=True)

    code: str
    label: str
    size: int
    settings: Step
    weight: Decimal | None = None
    story: str | None = None
    slug: str | None = None


async def test_a_form_of_the_app_changes_only_what_it_should(database: str) -> None:
    async with _with_a_box(database, form=StrictForm) as (client, read):
        async with db.session() as session:
            await session.execute(sa.update(Box).values(story="One\r\nTwo", weight=Decimal("1.5")))
        done = await _save(client, BOX)
        page = await client.get(done.assert_redirect().headers["location"])
        page.assert_see_text("Nothing was changed.")
        (await _save(client, BOX, size="6", settings='{"x": 2}')).assert_redirect()
        box = await read()
        assert (box.size, box.settings, box.story, box.slug) == (6, {"x": 2}, "One\r\nTwo", "")

        new = {"code": "c", "label": "Three", "settings": '{"x": 2}', "size": "1", "slug": ""}
        (await client.post("/admin/data/boxes/new", data=new)).assert_redirect()
        async with db.session() as session:
            assert (await session.get_one(Box, "c")).slug == ""


async def test_the_page_after_a_save_reads_from_the_primary(database: str) -> None:
    async with _with_a_box(database) as (client, _read):
        done = await _save(client, BOX, size="6")
        assert "karu_db_sticky" in done.headers["set-cookie"]


async def test_a_form_of_the_app_names_the_part_of_a_field(database: str) -> None:
    async with _with_a_box(database, form=BoxForm) as (client, _read):
        page = await _save(client, BOX, settings='{"x": "many"}')
        page.assert_status(422).assert_see('aria-describedby="field-settings-problem"')


class Filled(Base):
    """Has a default that only the database knows, so the constructor asks for a value."""

    __tablename__ = "filled"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    state: Mapped[str] = mapped_column(server_default="new")


def test_what_the_constructor_needs_is_required() -> None:
    form = sections_of([Resource(Filled, can_create=anyone)])["filled"].create_form
    assert form is not None
    assert [(item.name, item.required) for item in form.inputs] == [("state", True)]


def test_a_model_without_the_constructor_of_karu() -> None:
    section = sections_of([Resource(Plain, **OPEN)])["plains"]
    assert section.create_form is not None
    asked = {item.field.name: item.required for item in section.create_form.inputs}
    assert asked == {"name": True, "size": False}


class NoSuchField(BaseModel):
    nope: str


class HiddenField(BaseModel):
    door_code: str


class OwnRule(BaseModel):
    title: str

    @classmethod
    def authorize(cls) -> bool:
        return True


@pytest.mark.parametrize(
    ("resource", "problem"),
    [
        (Resource(Closed, can_create=anyone), "its constructor needs 'secret'"),
        (Resource(Event, form=NoSuchField, can_edit=anyone), "is not a column of Event"),
        (Resource(Event, form=OwnRule, can_edit=anyone), "use can_edit="),
        (Resource(Event, form=HiddenField, can_edit=anyone), "is not a column of Event"),
    ],
)
def test_a_form_that_cannot_work_stops_the_start(resource: Resource[Any], problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        sections_of([resource])
