"""Which routes can live together, and what a path that the probes use may look like."""

from __future__ import annotations

from typing import Any

import pytest

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.errors import StartupError
from karu.testing import TestClient
from karu.web import Request, Response, text


async def _ok(request: Request) -> Response:
    return text("route")


def _app(web: Any) -> App:
    return App(Options(env=read_testing_env({}), routes=Routes(web=web)))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("/{locale}/search", "/editor/{id:int}"),
        ("/{page:int}/a", "/about/{name}"),
        ("/{name}/{id:int}", "/x/edit"),
    ],
)
def test_typed_parameters_settle_a_conflict(first: str, second: str) -> None:
    _app(lambda r: (r.get(first, _ok), r.get(second, _ok)))


def test_where_settles_a_conflict() -> None:
    def web(r: Any) -> None:
        r.get("/{locale}/{slug}", _ok).where("locale", "en|fr")
        r.get("/admin/{page}", _ok)

    _app(web)


def test_routes_that_can_answer_one_url_still_conflict() -> None:
    with pytest.raises(StartupError, match="Conflicting routes"):
        _app(lambda r: (r.get("/{locale}/search", _ok), r.get("/editor/{page}", _ok)))


async def test_the_health_check_wins_over_a_parameter() -> None:
    async with TestClient(_app(lambda r: r.get("/{slug}", _ok))) as client:
        assert (await client.get("/up")).text == "ok"
        assert (await client.get("/down")).text == "route"


def test_a_route_for_the_health_path_is_refused() -> None:
    with pytest.raises(StartupError, match="collides with health check"):
        _app(lambda r: r.get("/up", _ok))


def test_a_response_takes_its_fields_by_name() -> None:
    with pytest.raises(TypeError):
        Response(b"<xml/>")  # ty: ignore[too-many-positional-arguments]
    assert Response(body=b"x").status == 200


def test_a_constraint_function_is_not_asked_at_startup() -> None:
    def positive(value: str) -> bool:
        return int(value) > 0

    def web(r: Any) -> None:
        r.get("/items/{id}", _ok).where("id", positive)
        r.get("/items/new", _ok)
        r.get("/{locale}/search", _ok).where("locale", lambda value: value == "en")
        r.get("/editor/{page}", _ok)

    with pytest.raises(StartupError, match="Conflicting routes") as error:
        _app(web)

    assert "/items/new" not in str(error.value)


def test_a_conflict_says_which_two_routes_they_are() -> None:
    def web(r: Any) -> None:
        r.get("/", _ok).name("home")
        r.get("/", _ok)

    with pytest.raises(StartupError) as error:
        _app(web)

    ours = f"'/' ({__name__}._ok"
    assert f"{ours}, named 'home') and {ours})" in str(error.value)
