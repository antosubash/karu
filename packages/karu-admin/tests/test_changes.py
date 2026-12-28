"""Adding the app's records and changing them."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum, StrEnum
from html import unescape
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from admin_app import Base, Browser, User, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.validation import Custom, MinLen, Unique, field
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, undefer, validates

from karu_admin import AdminPackage, Resource, anyone
from karu_admin.resources import sections_of

NEW, EDIT = "/admin/data/events/new", "/admin/data/events/edit/1"
MINIMAL = {"title": "Picnic", "seats": "5", "level": "LOW", "room": "small"}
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
    await schema.create("odds", _define_odds)
    await schema.create("people", _define_people)
    await schema.create("bosses", _define_bosses)
    await schema.create("photos", _define_photos)


TABLES = Migration(name="m5_create_events", up=_create_tables)
OPEN: dict[str, Any] = {"can_create": anyone, "can_edit": anyone}


@asynccontextmanager
async def _open(
    url: str, *resources: Resource[Any], timezone: str | None = None, **settings: str
) -> AsyncGenerator[Browser]:
    from dataclasses import replace

    panel = AdminPackage(resources=resources, can_enter=anyone)
    options = app_options(panel, TABLES, DB_URL=url, **settings)
    if timezone is not None:
        options = replace(
            options,
            configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, timezone=timezone)),
        )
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
        assert sent["sure"] == ""
        sent |= {
            **MINIMAL,
            "notes": "One\r\nTwo",
            "price": "9.5",
            "ratio": "0.25",
            "open": "false",
            "sure": "true",
            "level": "HIGH",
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
        ({"seats": "many"}, "must be a whole number"),
        ({"price": "1.234"}, "no more than 2 decimal places"),
        ({"ratio": "inf"}, "finite number"),
        ({"level": "9"}, "Input should be"),
        ({"room": "huge"}, "Input should be"),
        ({"starts_at": "soon"}, "can't be read"),
        ({"starts_at": "9999-12-31T23:59-01:00"}, "can't be read"),
        ({"code": "x"}, "must be a UUID"),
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
        # The browser goes to the field, which can be far down a long form.
        page.assert_see("autofocus")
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
    async with _open(database, Resource(Event, **OPEN), timezone="Europe/Vienna") as client:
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


class Box(Base):
    """Has the columns that a form gets wrong most easily."""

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


BOX = "/admin/data/boxes/edit/a"


@asynccontextmanager
async def _with_a_box(
    url: str, *, size: int = 5
) -> AsyncGenerator[tuple[Browser, Callable[[], Awaitable[Box]]]]:
    async def read() -> Box:
        async with db.session() as session:
            query = sa.select(Box).options(undefer(Box.story))
            return (await session.scalars(query)).one()

    async with _open(url, Resource(Box, **OPEN), timezone="Asia/Tokyo") as client:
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
        page = await _save(client, BOX, weight="1234567890.12340")
        page = await client.get(page.assert_redirect().headers["location"])
        page.assert_see_text("Nothing was changed.")
        assert (await read()).weight == Decimal("1234567890.1234")
        (await _save(client, BOX, weight="1e9999999")).assert_status(422)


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


class Tier(StrEnum):
    NONE = ""
    GOLD = "gold"


class PrefType(sa.TypeDecorator[Any]):
    """JSON that only takes the app's own objects."""

    impl = sa.JSON
    cache_ok = True


class Odd(Base):
    """Has the columns where SQLAlchemy or a browser has a mind of its own."""

    __tablename__ = "odds"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    bio: Mapped[str]
    tier: Mapped[Tier]
    size: Mapped[str] = mapped_column(sa.Enum("", "big", native_enum=False), default="big")
    rank: Mapped[Tier | None] = mapped_column(default="gold")
    nick: Mapped[str | None] = mapped_column(default="anon")
    sure: Mapped[bool | None] = mapped_column(default=True)
    tags: Mapped[Any] = mapped_column(orm.Json, nullable=True, default_factory=list)
    data: Mapped[Any] = mapped_column(sa.JSON, nullable=True, default=None)
    prefs: Mapped[Any] = mapped_column(PrefType, nullable=True, default=None)
    mood: Mapped[str] = mapped_column(default_factory=lambda: "new", insert_default="draft")
    alarm: Mapped[time | None] = mapped_column(sa.Time(timezone=True), default=None)
    story: Mapped[str | None] = mapped_column(sa.Text, deferred=True, default=None)
    rules: Mapped[str | None] = mapped_column(default=None)
    model_dump: Mapped[str | None] = mapped_column(default=None)
    value_rules: Mapped[str | None] = mapped_column(default=None)

    @validates("bio")
    def _check_bio(self, _name: str, value: str) -> str:
        if value == "bad":
            raise ValueError("Be polite.")
        return value


def _define_odds(t: Blueprint) -> None:
    t.id()
    t.string("bio")
    t.string("tier")
    t.string("size")
    t.string("rank").nullable()
    t.string("nick").nullable()
    t.boolean("sure").nullable()
    t.json("tags").nullable()
    t.json("data").nullable()
    t.json("prefs").nullable()
    t.string("mood")
    t.string("rules").nullable()
    t.string("model_dump").nullable()
    t.string("value_rules").nullable()
    t.time("alarm").nullable()
    t.text("story").nullable()


def _define_people(t: Blueprint) -> None:
    t.id()
    t.string("kind")
    t.string("name").nullable()


def _define_bosses(t: Blueprint) -> None:
    t.foreign_id("id").primary()
    t.integer("level")


ODDS, ODD = "/admin/data/odds/new", "/admin/data/odds/edit/1"


async def _odd() -> Odd:
    async with db.session() as session:
        return await session.get_one(Odd, 1)


async def test_what_is_left_empty_gets_the_default_that_the_page_names(database: str) -> None:
    async with _open(database, Resource(Odd, **OPEN)) as client:
        page = (await client.get(ODDS)).assert_see_text("Nick optional, otherwise anon")
        page.assert_see_text("Sure optional, otherwise Yes").assert_see_text("Rank optional, other")
        page.assert_dont_see("draft")
        for name in ("prefs", "alarm", "data"):
            page.assert_dont_see(f'name="{name}"')
        sent = _values(page) | {
            "bio": "x",
            "tier": "NONE",
            "tags": "null",
            "rules": "a",
            "model_dump": "b",
        }
        sent["value_rules"] = "c"
        (await client.post(ODDS, data=sent)).assert_redirect("/admin/data/odds/show/1")
        odd = await _odd()
        assert (odd.tier, odd.size, odd.rank) == (Tier.NONE, "big", Tier.GOLD)
        assert (odd.rules, odd.model_dump, odd.value_rules) == ("a", "b", "c")
        assert (odd.nick, odd.sure, odd.tags, odd.mood) == ("anon", True, [], "new")

        cleared = {"nick": "", "sure": "", "rank": "", "tags": "", "size": "(empty)"}
        (await _save(client, ODD, tier="GOLD", **cleared)).assert_redirect()
        odd = await _odd()
        assert (odd.tier, odd.size, odd.rank) == (Tier.GOLD, "", None)
        assert (odd.nick, odd.sure, odd.tags) == (None, None, None)


async def test_a_value_that_the_model_refuses_comes_back(database: str) -> None:
    async with _open(database, Resource(Odd, **OPEN)) as client:
        for url in (ODDS, ODD):
            page = await _save(client, url, bio="bad", tier="GOLD", nick="Kept")
            page.assert_status(422).assert_see_text("Be polite.").assert_see("Kept")
            (await _save(client, ODDS, bio="x", tier="GOLD")).assert_redirect()


async def test_a_browser_does_not_insist_on_what_was_always_empty(database: str) -> None:
    async with _open(database, Resource(Odd, **OPEN)) as client:
        (await client.get(ODDS)).assert_see('name="bio" required')
        (await _save(client, ODDS, bio="x", tier="GOLD")).assert_redirect()
        (await client.get(ODD)).assert_see('name="bio" required')
        async with db.session() as session:
            await session.execute(sa.text("UPDATE odds SET bio = ''"))
        (await client.get(ODD)).assert_dont_see('name="bio" required')


async def test_someone_deletes_the_record_at_the_same_moment(database: str) -> None:
    async def may_edit(_user: User, event: Event) -> bool:
        if event.seats == 7:  # stands for someone else, after the panel read the record
            async with db.session() as session:
                await session.execute(sa.text("DELETE FROM events"))
        return True

    async with _open(database, Resource(Event, can_create=anyone, can_edit=may_edit)) as client:
        (await client.post(NEW, data=MINIMAL)).assert_redirect()
        sent = _values(await client.get(EDIT)) | {"title": "Party"}
        async with db.session() as session:
            await session.execute(sa.text("UPDATE events SET seats = 7"))
        page = (await client.post(EDIT, data=sent)).assert_status(422)
        page.assert_see_text("Someone else changed this record").assert_see("Party")


async def test_a_rule_may_read_a_column_that_loads_later(database: str) -> None:
    def may_edit(_user: User, odd: Odd) -> bool:
        return odd.story != "locked"

    async with _open(database, Resource(Odd, can_create=anyone, can_edit=may_edit)) as client:
        (await _save(client, ODDS, bio="x", tier="GOLD")).assert_redirect()
        (await client.get("/admin/data/odds/show/1")).assert_ok().assert_see(ODD)


class Person(PlainBase):
    __tablename__ = "people"
    __mapper_args__ = {  # noqa: RUF012
        "polymorphic_on": "kind",
        "polymorphic_identity": "person",
        "with_polymorphic": "*",
    }

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str | None]


class Boss(Person):
    __tablename__ = "bosses"
    __mapper_args__ = {"polymorphic_identity": "boss"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("people.id"), primary_key=True)
    level: Mapped[int]


def test_a_key_that_the_table_above_fills_is_not_asked() -> None:
    form = sections_of([Resource(Boss, **OPEN)])["bosses"].create_form
    assert form is not None
    assert [item.name for item in form.inputs] == ["name", "level"]


async def test_a_record_with_a_table_for_each_subclass_is_changed(database: str) -> None:
    async with _open(database, Resource(Person, **OPEN, can_delete=anyone)) as client:
        (await _save(client, "/admin/data/people/new", name="Ada")).assert_redirect()
        (await _save(client, "/admin/data/people/edit/1", name="Bo")).assert_redirect()
        async with db.session() as session:
            assert (await session.get_one(Person, 1)).name == "Bo"
        (await client.post("/admin/data/people/delete/1")).assert_redirect()


class Clock(sa.TypeDecorator[time]):
    impl = sa.String
    cache_ok = True
    python_type = time


class Alarm(PlainBase):
    __tablename__ = "alarms"

    id: Mapped[int] = mapped_column(primary_key=True)
    rings_at: Mapped[time] = mapped_column(Clock)


class Photo(PlainBase):
    __tablename__ = "photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    image: Mapped[bytes]


def _define_photos(t: Blueprint) -> None:
    t.id()
    t.binary("image")


async def test_a_value_that_the_form_cannot_ask_for(database: str) -> None:
    async with _open(database, Resource(Photo, **OPEN)) as client:
        page = await _save(client, "/admin/data/photos/new")
        page.assert_status(422).assert_see_text(
            "needs a value that was left empty or isn't in this form"
        )


def test_types_of_the_app() -> None:
    form = sections_of([Resource(Alarm, **OPEN)])["alarms"].create_form
    assert form is not None
    assert [(item.name, item.kind) for item in form.inputs] == [("rings_at", "time")]


async def test_what_a_browser_cannot_show_stays(database: str) -> None:
    async with _open(database, Resource(Event, **OPEN)) as client:
        tags = '{"a": NaN}' if database.startswith("sqlite") else "null"
        async with db.session() as session:
            ratio = float("inf")
            session.add(Event(title="Odd", seats=1, level=Level.LOW, room="big", ratio=ratio))
            await session.flush()
            await session.execute(sa.text("UPDATE events SET tags = :tags"), {"tags": tags})
        (await _save(client, EDIT, seats="2")).assert_redirect()
        event = await _event()
        assert (event.seats, event.ratio) == (2, float("inf"))


async def test_a_moment_that_stands_for_never_is_shown_and_stays(database: str) -> None:
    never = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
    async with _open(
        database,
        Resource(Event, columns=(Event.title, Event.starts_at), **OPEN),
        timezone="Europe/Vienna",
    ) as client:
        async with db.session() as session:
            session.add(Event(title="Odd", seats=1, level=Level.LOW, room="big", starts_at=never))
        for page in ("/admin/data/events", EDIT.replace("edit", "show")):
            (await client.get(page)).assert_ok().assert_see_text("Dec 31, 9999")
        (await _save(client, EDIT, seats="2")).assert_redirect()
        event = await _event()
        assert (event.seats, event.starts_at) == (2, never)


async def test_the_page_after_a_save_reads_from_the_primary(database: str) -> None:
    async with _with_a_box(database) as (client, _read):
        done = await _save(client, BOX, size="6")
        assert "karu_db_sticky" in done.headers["set-cookie"]


class Filled(Base):
    """Has a default that only the database knows, so the constructor asks for a value."""

    __tablename__ = "filled"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    state: Mapped[str] = mapped_column(server_default="new")


def test_long_decimals_are_told_apart() -> None:
    form = sections_of([Resource(Box, **OPEN)])["boxes"].edit_form
    assert form is not None
    weight = next(item for item in form.inputs if item.name == "weight")
    long = "12345678901234567890.123456789"
    assert weight.mark(f"{long}1") != weight.mark(f"{long}2")
    assert weight.mark(f"{long}0") == weight.mark(long)


def test_what_the_constructor_needs_is_required() -> None:
    form = sections_of([Resource(Filled, can_create=anyone)])["filled"].create_form
    assert form is not None
    assert [(item.name, item.required) for item in form.inputs] == [("state", True)]


def test_a_model_without_the_constructor_of_karu() -> None:
    section = sections_of([Resource(Plain, **OPEN)])["plains"]
    assert section.create_form is not None
    asked = {item.field.name: item.required for item in section.create_form.inputs}
    assert asked == {"name": True, "size": False}


def _no_shouting(value: str) -> str | None:
    return "Don't shout." if value.isupper() else None


async def test_an_app_chooses_the_fields_and_adds_rules(database: str) -> None:
    posts = Resource(
        Event,
        fields=(Event.title, Event.seats, Event.level, Event.room),
        rules=(
            field("title", MinLen(3), Unique(Event)),
            field("title", Custom(_no_shouting)),
        ),
        labels={"title": "Name", "ratio": "Share"},
        **OPEN,
    )
    async with _open(database, posts) as client:
        page = (await client.get(NEW)).assert_ok().assert_dont_see('name="notes"')
        page.assert_see_text("Name").assert_dont_see("Title")
        for title, said in (("TEA", "Don't shout."), ("ab", "at least 3")):
            page = await client.post(NEW, data=MINIMAL | {"title": title})
            page.assert_status(422).assert_see_text(said)
        (await client.post(NEW, data=MINIMAL)).assert_redirect()
        page = await client.post(NEW, data=MINIMAL)
        page.assert_status(422).assert_see('id="field-title-problem"')

        async with db.session() as session:
            await session.execute(sa.text("UPDATE events SET title = 'OLD'"))
        sent = _values(await client.get(EDIT)) | {"title": "New", "seats": "9", "notes": "x"}
        for _click in range(2):
            (await client.post(EDIT, data=sent)).assert_redirect()
        async with db.session() as session:
            await session.execute(sa.text("UPDATE events SET title = 'OLD', seats = 1"))
        (await _save(client, EDIT, seats="9", notes="x")).assert_redirect()
        event = await _event()
        assert (event.title, event.seats, event.notes) == ("OLD", 9, "")
        (await client.get("/admin/data/events/show/1")).assert_see_text("Share")


@pytest.mark.parametrize(
    ("resource", "problem"),
    [
        (Resource(Closed, can_create=anyone), "its constructor needs 'secret'"),
        (Resource(Event, fields=(Event.title,), can_create=anyone), "its constructor needs"),
        (Resource(Event, fields=(Event.door_code,), can_edit=anyone), "hidden or encrypted"),
        (Resource(Event, fields=(Event.id,), can_edit=anyone), "no form can change"),
        (Resource(Event, fields=(Event.title,)), "no form can change"),
        (Resource(Event, rules=(field("nope", MinLen(1)),), can_edit=anyone), "checks 'nope'"),
        (Resource(Event, labels={"nope": "x"}), "names 'nope'"),
    ],
)
def test_a_form_that_cannot_work_stops_the_start(resource: Resource[Any], problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        sections_of([resource])


def test_custom_type_decorators_over_other_impls_build_forms() -> None:
    class JsonText(sa.TypeDecorator[str]):
        impl = sa.JSON
        cache_ok = True

        @property
        def python_type(self) -> type[str]:
            return str

    class TextDecimal(sa.TypeDecorator[Decimal]):
        impl = sa.String
        cache_ok = True

        @property
        def python_type(self) -> type[Decimal]:
            return Decimal

    class TextMoment(sa.TypeDecorator[datetime]):
        impl = sa.String
        cache_ok = True

        @property
        def python_type(self) -> type[datetime]:
            return datetime

    class BinaryText(sa.TypeDecorator[str]):
        impl = sa.LargeBinary(4)
        cache_ok = True

        @property
        def python_type(self) -> type[str]:
            return str

    class FloatDecimal(sa.TypeDecorator[Decimal]):
        impl = sa.Float(precision=2)
        cache_ok = True

        @property
        def python_type(self) -> type[Decimal]:
            return Decimal

    class Decorated(Base):
        __tablename__ = "decorated"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        label: Mapped[str] = mapped_column(JsonText())
        raw_text: Mapped[str] = mapped_column(BinaryText())
        amount: Mapped[Decimal] = mapped_column(TextDecimal())
        approx: Mapped[Decimal] = mapped_column(FloatDecimal())
        happened_at: Mapped[datetime] = mapped_column(TextMoment())

    section = sections_of([Resource(Decorated, can_create=anyone, can_edit=anyone)])["decorated"]
    assert section.create_form is not None
    assert section.edit_form is not None
    kinds = {item.name: item.kind for item in section.create_form.inputs}
    assert kinds == {
        "label": "text",
        "raw_text": "text",
        "amount": "decimal",
        "approx": "decimal",
        "happened_at": "datetime-local",
    }
    by_name = {item.name: item for item in section.create_form.inputs}
    assert by_name["label"].read("hello") == "hello"
    assert by_name["amount"].read("12.50") == "12.50"
    parsed_moment = by_name["happened_at"].read("2026-05-01T12:30:00")
    assert isinstance(parsed_moment, datetime) and parsed_moment.tzinfo is None
    # LargeBinary(4).length and Float(precision=2).precision must not become str/Decimal limits.
    validated = section.create_form.model.model_validate(
        {
            "label": "hello",
            "raw_text": "longer than four bytes",
            "amount": "12.50",
            "approx": "12345.6789",
            "happened_at": parsed_moment,
        }
    )
    dumped = validated.model_dump()
    assert dumped["raw_text"] == "longer than four bytes"
    assert dumped["approx"] == Decimal("12345.6789")


async def test_a_time_that_the_clocks_skip_is_refused() -> None:
    """In Vienna the clocks go from 2:00 to 3:00 on this day."""
    url, events = "sqlite+aiosqlite:///:memory:", Resource(Event, **OPEN)
    async with _open(url, events, timezone="Europe/Vienna") as client:
        sent = {**MINIMAL, "starts_at": "2026-03-29T02:30"}
        page = (await client.post(NEW, data=sent)).assert_status(422)
        page.assert_see_text("02:30 does not exist on 2026-03-29").assert_see("2026-03-29T02:30")
