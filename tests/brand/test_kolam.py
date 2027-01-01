"""Tests for the kolam of an app: the drawing, its address and its place in the theme."""

from __future__ import annotations

from xml.etree import ElementTree

import pytest

from karu import App, Brand, Options, Routes
from karu.brand import KOLAM_PATH, ThemeTokens, kolam_svg, render_theme_css
from karu.config import Env
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text


def _app(name: str, *, routes: Routes | None = None) -> App:
    env = Env({"APP_ENV": "testing"})
    return App(Options(env=env, brand=Brand(name=name), routes=routes or Routes()))


@pytest.mark.parametrize("name", ["", "Karu", "கரு", "</svg><script>", "x" * 500])
def test_every_name_gives_a_drawing_that_does_not_contain_it(name: str) -> None:
    svg = kolam_svg(name)
    root = ElementTree.fromstring(svg)  # noqa: S314 - our own drawing
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    lines, dots = root
    assert lines.attrib["d"].count("M") == 41 * 4
    assert dots.attrib["d"].count("M") == 41
    assert "script" not in svg


def test_a_name_keeps_its_drawing_and_names_differ() -> None:
    assert kolam_svg("Karu") == kolam_svg("Karu")
    assert len({kolam_svg(f"App {n}") for n in range(200)}) > 150


def test_the_lines_of_a_drawing_are_closed() -> None:
    lines = ElementTree.fromstring(kolam_svg("Karu"))[0].attrib["d"]  # noqa: S314
    ends: dict[tuple[str, str], int] = {}
    for piece in lines.split("M")[1:]:
        numbers = piece.replace("C", " ").split()
        for end in ((numbers[0], numbers[1]), (numbers[-2], numbers[-1])):
            ends[end] = ends.get(end, 0) + 1
    # Two pieces meet where a line turns back, and four where two lines cross.
    assert set(ends.values()) == {2, 4}


async def test_the_theme_names_the_drawing_of_the_app_and_the_app_serves_it() -> None:
    app = _app("Northstar")
    async with TestClient(app) as client:
        css = await client.get(app.theme_stylesheet.url)
        assert f'--karu-kolam: url("{app.kolam.url}");' in css.text
        drawing = await client.get(app.kolam.url)
        drawing.assert_ok()
        assert drawing.text == kolam_svg("Northstar")
        assert drawing.headers["content-type"] == "image/svg+xml"
        assert drawing.headers["x-content-type-options"] == "nosniff"
        assert drawing.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert (await client.get(KOLAM_PATH)).headers["cache-control"] == "no-cache"


def test_another_name_gives_the_theme_another_address() -> None:
    assert _app("Northstar").theme_stylesheet.url != _app("Acme").theme_stylesheet.url


async def test_a_route_of_the_app_wins_and_a_wildcard_does_not() -> None:
    async def own(request: Request) -> Response:
        del request
        return text("own")

    def exact(r: Router) -> None:
        r.get(KOLAM_PATH, own)

    def wildcard(r: Router) -> None:
        r.get("/{slug:path}", own)

    async with TestClient(_app("Acme", routes=Routes(web=exact))) as client:
        assert (await client.get(KOLAM_PATH)).text == "own"
    async with TestClient(_app("Acme", routes=Routes(web=wildcard))) as client:
        assert (await client.get(KOLAM_PATH)).text == kolam_svg("Acme")


def test_a_stylesheet_without_an_app_names_no_drawing() -> None:
    assert b"--karu-kolam" not in render_theme_css(ThemeTokens())
