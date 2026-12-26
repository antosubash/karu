"""Dates and times from a form have no time zone: they are read in ``APP_TIMEZONE``."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import (
    AliasPath,
    AwareDatetime,
    BaseModel,
    Field,
    NaiveDatetime,
    model_validator,
)

from karu import Options, Routes
from karu.config.models import AppConfig, Config
from karu.dates import from_wall_time, to_datetime_local
from karu.testing import TestClient
from karu.validation import Custom, field, validate_request
from karu.validation._moments import read_moments
from karu.view import ViewEngine
from karu.view._ssr_helpers import register_ssr_helpers
from karu.web import Request, Response, json_response

_ZONE = "Europe/Vienna"
_OLD = "1890-01-01T10:00"


class _Item(BaseModel):
    at: datetime


class _Visit(BaseModel):
    title: str = ""
    due_at: datetime
    seen_at: AwareDatetime | None = None
    wall_at: NaiveDatetime | None = None
    on: date | None = None
    items: list[_Item] = []

    @model_validator(mode="after")
    def _compare(self) -> _Visit:
        assert self.due_at > datetime(2000, 1, 1, tzinfo=UTC), "Too old."
        return self


async def _store(request: Request) -> Response:
    async def future(value: Any, ctx: Any) -> str | None:
        return None if ctx.parsed(value) > datetime(2001, 1, 1, tzinfo=UTC) else "Too early."

    visit = await validate_request(request, _Visit, field("due_at", Custom(future)))
    return json_response(
        {
            "due_at": visit.due_at.astimezone(UTC).isoformat(),
            "seen_at": visit.seen_at and visit.seen_at.astimezone(UTC).isoformat(),
            "wall_at": visit.wall_at and visit.wall_at.isoformat(),
            "items": [item.at.astimezone(UTC).isoformat() for item in visit.items],
        }
    )


def _options() -> Options:
    def register(r: Any) -> None:
        r.post("/visits", _store)
        r.post("/api/visits", _store)

    return Options(
        config=Config(app=AppConfig(timezone=_ZONE, env="testing")),
        routes=Routes(web=register),
    )


async def _send(path: str, **kwargs: Any) -> Any:
    async with TestClient(_options()) as client:
        return await client.without_csrf().post(path, **kwargs)


async def test_form_values_are_read_in_the_app_time_zone() -> None:
    response = await _send(
        "/visits",
        data={
            "due_at": "2026-07-01T10:30",
            "seen_at": "2026-01-01T10:30",
            "wall_at": "2026-07-01T10:30",
            "items[0][at]": "2026-07-01T00:00",
        },
    )
    assert response.json() == {
        "due_at": "2026-07-01T08:30:00+00:00",
        "seen_at": "2026-01-01T09:30:00+00:00",
        "wall_at": "2026-07-01T10:30:00",
        "items": ["2026-06-30T22:00:00+00:00"],
    }


async def test_a_value_with_a_time_zone_keeps_it() -> None:
    response = await _send("/visits", data={"due_at": "2026-07-01T10:30Z"})
    assert response.json()["due_at"] == "2026-07-01T10:30:00+00:00"


async def test_an_inertia_form_is_a_form() -> None:
    response = await _send(
        "/visits", json={"due_at": "2026-07-01T10:30"}, headers={"X-Inertia": "true"}
    )
    assert response.json()["due_at"] == "2026-07-01T08:30:00+00:00"


async def test_json_without_a_time_zone_is_refused_at_the_field() -> None:
    for path in ("/visits", "/api/visits"):
        response = await _send(
            path,
            json={"due_at": "2026-07-01T10:30", "items": [{"at": "2026-07-01 10:30"}]},
            headers={"Accept": "application/json"},
        )
        assert response.status_code == 422
        assert response.json()["errors"] == {
            "due_at": ["The due at field must include a time zone, such as 2026-05-01T09:00:00Z."],
            "items.0.at": [
                "The items.0.at field must include a time zone, such as 2026-05-01T09:00:00Z."
            ],
        }


async def test_an_api_form_without_a_time_zone_is_refused() -> None:
    response = await _send(
        "/api/visits", data={"due_at": "2026-07-01T10:30"}, headers={"Accept": "application/json"}
    )
    assert response.status_code == 422


async def test_a_time_that_the_clocks_skip_is_refused() -> None:
    response = await _send(
        "/visits", data={"due_at": "2026-03-29T02:30"}, headers={"Accept": "application/json"}
    )
    assert response.json()["errors"] == {
        "due_at": [
            "The due at field: 02:30 does not exist on 2026-03-29, because the clocks go forward."
        ]
    }


async def test_a_time_that_happens_twice_is_the_first_one() -> None:
    response = await _send("/visits", data={"due_at": "2026-10-25T02:30"})
    assert response.json()["due_at"] == "2026-10-25T00:30:00+00:00"


async def test_a_moment_that_utc_cannot_hold_is_refused() -> None:
    for value in ("0001-01-01T00:00", "9999-12-31T23:00-05:00"):
        response = await _send(
            "/visits", data={"due_at": value}, headers={"Accept": "application/json"}
        )
        assert response.status_code == 422, value
        assert "The due at field is out of range." in response.json()["errors"]["due_at"]


async def test_a_time_before_standard_time_is_accepted() -> None:
    response = await _send("/visits", data={"due_at": "2001-01-02T10:00", "seen_at": _OLD})
    assert response.json()["seen_at"] == "1890-01-01T08:54:39+00:00"

    read, _ = read_moments(_Item, {"at": "1890-01-01T00:30"}, ZoneInfo(_ZONE), strict=False)
    assert read["at"].startswith("1890-01-01T00:30")


type _List[T] = list[T]
type _Nest[T] = list[_Nest[T]]


class _Aliased(BaseModel):
    numbers: _List[int] = []
    times: _List[datetime] = []
    tree: _Nest[int] = []


class _Path(BaseModel):
    at: datetime = Field(validation_alias=AliasPath("meta", "at"))


async def test_generic_aliases_and_alias_paths_are_followed() -> None:
    zone = ZoneInfo(_ZONE)
    read, problems = read_moments(
        _Aliased, {"times": ["2026-07-01T10:00"], "tree": [[]]}, zone, strict=False
    )
    assert read["times"] == ["2026-07-01T10:00:00+02:00"]
    assert not problems
    read, problems = read_moments(_Path, {"meta": {"at": "2026-07-01T10:00"}}, zone, strict=True)
    assert read == {"meta": {"at": "2026-07-01T10:00:00+02:00"}}
    assert [problem.path for problem in problems] == ["meta.at"]


async def _search(request: Request) -> Response:
    found = await request.validate_query(_Item)
    return json_response({"at": found.at.astimezone(UTC).isoformat()})


async def test_a_query_string_and_a_precognition_request_come_from_a_page() -> None:
    def register(r: Any) -> None:
        r.get("/search", _search)
        r.post("/check", _store).precognitive()

    options = replace(_options(), routes=Routes(web=register))
    async with TestClient(options) as client:
        found = await client.get("/search?at=2026-07-01T10:00")
        assert found.json() == {"at": "2026-07-01T08:00:00+00:00"}
        checked = await client.without_csrf().post(
            "/check", json={"due_at": "2026-07-01T10:00"}, headers={"Precognition": "true"}
        )
        assert checked.status_code == 204


def test_the_template_filter_fills_a_datetime_local_input() -> None:
    engine = ViewEngine(".")
    register_ssr_helpers(engine)
    template = engine.env.from_string("{{ at|datetime_local }}")
    assert template.render(at=datetime(2026, 7, 1, 8, 30, tzinfo=UTC)) == "2026-07-01T08:30"


def test_wall_time_helpers() -> None:
    moment = from_wall_time(datetime(2026, 7, 1, 10, 30), _ZONE)
    assert moment.astimezone(UTC) == datetime(2026, 7, 1, 8, 30, tzinfo=UTC)
    assert to_datetime_local(moment.astimezone(UTC), _ZONE) == "2026-07-01T10:30"
    assert to_datetime_local(None) == ""
    assert to_datetime_local("half typed") == "half typed"
