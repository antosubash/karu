"""Pages that other packages and apps add to the panel."""

from __future__ import annotations

import re
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from admin_app import Browser, User, app_options
from karu import App, Options, Routes, StartupError, db
from karu.auth import Ability
from karu.cache import MemoryStore
from karu.i18n import gettext_noop
from karu.routing import Router
from karu.view import view
from karu.web import NotFoundError, Request, Response, html, redirect, text
from sqlalchemy import select

from karu_admin import AdminPackage, AdminPages, Resource, anyone, page, record_change
from karu_admin.models import AdminChange

README = Path(__file__).parents[1] / "README.md"

TEMPLATE = """{% extends "admin::layout" %}
{% block title %}Teams{% endblock %}
{% block content %}
<p>{{ greeting }}</p>
<form method="post" action="{{ route_path('admin.teams.store') }}">{{ csrf_field() }}</form>
{% endblock %}
"""

SPANISH = """msgid ""
msgstr "Content-Type: text/plain; charset=utf-8\\n"

msgid "Teams"
msgstr "Equipos"

msgid "Added a team"
msgstr "Añadió un equipo"

msgid "Name"
msgstr "Nombre"
"""


async def _index(_request: Request) -> Response:
    return await page("teams", {"greeting": "Hello", "section": "mine", "tool": "history"})


async def _store(request: Request) -> Response:
    await record_change("teams", gettext_noop("Added a team"), "Blue", fields=("Name",))
    request.session.flash("admin_status", "Saved.")
    return redirect(request.app.urls.route_path("admin.teams.index"), status=303)


async def _missing(_request: Request) -> Response:
    raise NotFoundError()


def _routes(router: Router) -> None:
    router.get("/", _index).name("index")
    router.post("/", _store).name("store")
    router.get("/members/{member}", _missing).name("members.show")


TEAMS = AdminPages(name="teams", label=gettext_noop("Teams"), routes=_routes)


def _is_bo(user: Any) -> bool:
    return user.name == "Bo"


def _options(tmp_path: Path, panel: AdminPackage, *, locale: str = "en", **changes: Any) -> Options:
    (tmp_path / "views").mkdir(exist_ok=True)
    (tmp_path / "views" / "teams.html").write_text(TEMPLATE)
    folder = tmp_path / "locales" / "es" / "LC_MESSAGES"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "messages.po").write_text(SPANISH, encoding="utf-8")
    return replace(
        app_options(panel),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, locale=locale)),
        views_path=str(tmp_path / "views"),
        locales_path=str(tmp_path / "locales"),
        cache_stores={"default": MemoryStore()},
        **changes,
    )


@asynccontextmanager
async def _open(
    tmp_path: Path, panel: AdminPackage | None = None, *, who: str = "Ada", **changes: Any
) -> AsyncGenerator[Browser]:
    panel = panel or AdminPackage(pages=(TEAMS,), can_enter=anyone, can_operate=anyone)
    async with Browser(_options(tmp_path, panel, **changes)) as client, client.refresh_database():
        async with db.session() as session:
            session.add(user := User(name=who, email=f"{who}@example.com", password="x"))
        client.acting_as(user)
        with client.without_csrf():
            yield client


async def _entries() -> list[tuple[str, str, str | None, str | None, str | None]]:
    async with db.session() as session:
        found = await session.scalars(select(AdminChange).order_by(AdminChange.id))
        return [(c.action, c.target, c.section, c.fields, c.user_name) for c in found]


async def test_an_operator_uses_an_added_page(tmp_path: Path) -> None:
    async with _open(tmp_path) as client:
        shown = (await client.get("/admin/teams")).assert_ok().assert_see_text("Hello")
        shown.assert_see('<a href="/admin/teams" aria-current="page">Teams</a>')
        assert shown.text.count('aria-current="page"') == 1
        assert shown.headers["cache-control"] == "no-store"
        assert "default-src 'self'" in shown.headers["content-security-policy"]
        assert shown.headers["x-frame-options"] == "DENY"
        overview = (await client.get("/admin")).assert_see('<a href="/admin/teams">Teams</a>')
        assert overview.text.count('aria-current="page"') == 1
        (await client.post("/admin/teams")).assert_redirect("/admin/teams")
        (await client.get("/admin/teams")).assert_see_text("Saved.")


@pytest.mark.parametrize(("who", "sees"), [("Ada", False), ("Bo", True)])
async def test_the_overview_lists_the_added_pages_of_the_reader(
    tmp_path: Path, who: str, sees: bool
) -> None:
    panel = AdminPackage(pages=(replace(TEAMS, can_view=_is_bo),), can_enter=anyone)
    async with _open(tmp_path, panel, who=who) as client:
        shown = (await client.get("/admin")).assert_ok()
        content = shown.text.split('<main id="content"')[1]
        assert ("<h2>More</h2>" in content) is sees
        assert ('<a href="/admin/teams">Teams</a>' in content) is sees
        assert ("<h2>The app</h2>" in content) is sees


@pytest.mark.parametrize("how", ["view", "router.view"])
async def test_a_page_rendered_without_page_has_the_menu(tmp_path: Path, how: str) -> None:
    async def index(_request: Request) -> Response:
        return view("teams", {"greeting": "Hello"})

    def routes(router: Router) -> None:
        if how == "view":
            router.get("/", index).name("index")
        else:
            router.view("/", "teams", {"greeting": "Hello"}).name("index")
        router.post("/", _store).name("store")

    panel = AdminPackage(
        (Resource(User),),
        pages=(replace(TEAMS, routes=routes),),
        can_enter=anyone,
        can_operate=anyone,
    )
    async with _open(tmp_path, panel) as client:
        shown = (await client.get("/admin/teams")).assert_ok().assert_see_text("Hello")
        shown.assert_see('<a href="/admin/teams" aria-current="page">Teams</a>')
        shown.assert_see('href="/admin/data/users"').assert_see('href="/admin/history"')
        assert shown.text.count('aria-current="page"') == 1


async def test_a_guest_is_sent_to_the_sign_in(tmp_path: Path) -> None:
    panel = AdminPackage(pages=(TEAMS,), can_enter=anyone, can_operate=anyone)
    async with Browser(_options(tmp_path, panel)) as client, client.refresh_database():
        (await client.get("/admin/teams")).assert_redirect("/admin/login")
        (await client.get("/admin/teams/nothing")).assert_redirect("/admin/login")


@pytest.mark.parametrize(
    "rules",
    [
        {},  # nobody is an operator
        {"can_operate": _is_bo},
        {"can_operate": anyone, "can_view": _is_bo},
        {"can_operate": anyone, "can_view": Ability(_is_bo)},
    ],
)
async def test_those_without_the_right_are_shut_out(tmp_path: Path, rules: dict[str, Any]) -> None:
    pages = replace(TEAMS, can_view=rules.get("can_view"))
    panel = AdminPackage(pages=(pages,), can_enter=anyone)
    if "can_operate" in rules:
        panel = replace(panel, can_operate=rules["can_operate"])
    async with _open(tmp_path, panel) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see("/admin/teams")
        (await client.get("/admin/teams")).assert_forbidden().assert_see_text("No access")
        (await client.get("/admin/teams/members/1")).assert_forbidden()
        (await client.post("/admin/teams")).assert_forbidden()
        assert await _entries() == []


async def test_can_view_can_let_in_who_is_no_operator(tmp_path: Path) -> None:
    pages = replace(TEAMS, can_view=_is_bo)
    async with _open(tmp_path, AdminPackage(pages=(pages,), can_enter=anyone), who="Bo") as client:
        (await client.get("/admin")).assert_see('href="/admin/teams"')
        (await client.get("/admin/teams")).assert_ok()
        (await client.get("/admin/jobs")).assert_forbidden()


async def test_can_view_lets_nobody_past_can_enter(tmp_path: Path) -> None:
    pages = replace(TEAMS, can_view=anyone)
    async with _open(tmp_path, AdminPackage(pages=(pages,))) as client:
        (await client.get("/admin/teams")).assert_forbidden()


async def test_a_form_without_its_token_is_refused(tmp_path: Path) -> None:
    panel = AdminPackage(pages=(TEAMS,), can_enter=anyone, can_operate=anyone)
    async with Browser(_options(tmp_path, panel)) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.acting_as(ada)
        (await client.post("/admin/teams")).assert_status(419)
        shown = await client.get("/admin/teams")
        token = re.search(r'name="_token" value="([^"]+)"', shown.text)
        assert token is not None
        (await client.post("/admin/teams", data={"_token": token[1]})).assert_status(303)
        assert len(await _entries()) == 1


async def test_errors_below_added_pages_are_the_panels(tmp_path: Path) -> None:
    async with _open(tmp_path) as client:
        for address in ("/admin/teams/members/1", "/admin/teams/nothing"):
            (await client.get(address)).assert_not_found().assert_see_text("Back to the overview")
        (await client.get("/admin/teams/nothing/at/all")).assert_not_found()


async def test_the_menu_and_the_history_are_translated(tmp_path: Path) -> None:
    async with _open(tmp_path, locale="es") as client:
        (await client.get("/admin")).assert_see('<a href="/admin/teams">Equipos</a>')
        await client.post("/admin/teams")
        shown = (await client.get("/admin/history")).assert_ok()
        for words in ("Añadió un equipo", "Equipos Blue", "Nombre"):
            shown.assert_see_text(words)


async def test_an_entry_names_what_was_done_and_links_nowhere(tmp_path: Path) -> None:
    async with _open(tmp_path) as client:
        await client.post("/admin/teams")
        assert await _entries() == [
            ("Added a team", "Blue", "pages/teams", "Name", "Ada@example.com")
        ]
        shown = (await client.get("/admin/history")).assert_see_text("Teams Blue")
        shown.assert_dont_see("section=pages").assert_dont_see("/data/pages")
        (await client.get("/admin/history?section=pages/teams&record=Blue")).assert_ok()


async def test_a_page_named_like_a_model_does_not_link_to_its_records(tmp_path: Path) -> None:
    pages = replace(TEAMS, name="users")

    async def store(_request: Request) -> Response:
        await record_change("users", "record.update", "1")
        return text("done")

    def routes(router: Router) -> None:
        router.get("/", _index).name("index")
        router.post("/", store).name("store")

    panel = AdminPackage(
        (Resource(User),),
        pages=(replace(pages, routes=routes),),
        can_enter=anyone,
        can_operate=anyone,
    )
    async with _open(tmp_path, panel) as client:
        await client.post("/admin/users")
        shown = (await client.get("/admin/history")).assert_see_text("record.update")
        shown.assert_dont_see("/admin/data/users/show/1")


async def test_an_entry_is_kept_after_its_pages_are_gone(tmp_path: Path) -> None:
    async with _open(tmp_path, AdminPackage(can_enter=anyone, can_operate=anyone)) as client:
        async with db.session() as session:
            session.add(
                AdminChange(
                    made_at=client.app.clock.now(),
                    action="Added a team",
                    target="Blue",
                    section="pages/teams",
                )
            )
        (await client.get("/admin/history")).assert_ok().assert_see_text("teams Blue")


@pytest.mark.parametrize("opened", [db.session, db.transaction])
async def test_an_entry_is_saved_with_the_change_or_not_at_all(
    tmp_path: Path, database: str, opened: Any
) -> None:
    panel = AdminPackage(pages=(TEAMS,))
    options = replace(
        _options(tmp_path, panel),
        env=app_options(DB_URL=database).env,
    )
    async with Browser(options) as client, client.refresh_database(), client.app.scope():

        async def change() -> None:
            async with opened() as scope:
                if opened is db.session:
                    scope.add(User(name="Blue", email="blue@example.com", password="x"))
                await record_change("teams", "Added a team", "Blue")
                raise LookupError

        with pytest.raises(LookupError):
            await change()
        assert await _entries() == []
        async with opened() as scope:
            if opened is db.session:
                scope.add(User(name="Red", email="red@example.com", password="x"))
            await record_change("teams", "Added a team", "x" * 600)
        [(_, target, _, fields, who)] = await _entries()
        assert (len(target), fields, who) == (500, None, None)


async def test_record_change_refuses_mistakes(tmp_path: Path) -> None:
    async with _open(tmp_path) as client, client.app.scope():
        with pytest.raises(ValueError, match="no AdminPages called 'team'"):
            await record_change("team", "Added", "Blue")
        for action in ("", "x" * 256):
            with pytest.raises(ValueError, match="needs an action"):
                await record_change("teams", action, "Blue")
        with pytest.raises(TypeError, match="takes several names"):
            await record_change("teams", "Added", "Blue", fields="name")
        assert await _entries() == []


@pytest.mark.parametrize("path", ["/back/office/", "/"])
async def test_added_pages_follow_the_address_of_the_panel(tmp_path: Path, path: str) -> None:
    panel = AdminPackage(path=path, pages=(TEAMS,), can_enter=anyone, can_operate=anyone)
    base = path.rstrip("/")
    async with _open(tmp_path, panel) as client:
        shown = (await client.get(f"{base}/teams")).assert_ok()
        shown.assert_see(f'<a href="{base}/teams" aria-current="page">Teams</a>')
        (await client.post(f"{base}/teams")).assert_redirect(f"{base}/teams")
        (await client.get(f"{base}/teams/members/1")).assert_not_found()


async def test_a_root_panel_keeps_the_apps_routes(tmp_path: Path) -> None:
    async def ping(_request: Request) -> Response:
        return html("pong")

    panel = AdminPackage(path="/", pages=(TEAMS,), can_enter=anyone, can_operate=anyone)
    routes = Routes(web=lambda router: router.get("/ping", ping).name("ping"))
    async with _open(tmp_path, panel, routes=routes) as client:
        (await client.get("/ping")).assert_ok().assert_see("pong")


def _without(router: Router) -> None:
    router.get("/", _index).without("RequireViewer")


def _without_csrf(router: Router) -> None:
    from karu.session import ValidateCSRFToken

    router.get("/", _index)
    router.without(ValidateCSRFToken).group(lambda r: r.post("/", _store))


def _stacked(router: Router) -> None:
    router.get("/", _index)
    router.stack("api").group(lambda r: r.post("/", _store))


def _shared(router: Router) -> None:
    router.get("/", _index).shareable()


def _socket(router: Router) -> None:
    router.get("/", _index)
    router.websocket("/live", _index)


def _no_index(router: Router) -> None:
    router.get("/all", _index)
    router.post("/", _store)


def _twice(router: Router) -> None:
    router.get("/", _index)
    router.get("/", _missing)


@pytest.mark.parametrize(
    ("pages", "message"),
    [
        *(
            (replace(TEAMS, name=name), "isn't a name")
            for name in ("", "A", "a/b", "_x", "a b", "a-", "a_", "a--b", "a-_b")
        ),
        (replace(TEAMS, name="x" * 101), "isn't a name"),
        ((TEAMS, TEAMS), "Two AdminPages are called 'teams'"),
        (replace(TEAMS, label=""), "needs a label"),
        (replace(TEAMS, routes=_without), "would get around"),
        (replace(TEAMS, routes=_without_csrf), "would get around"),
        (replace(TEAMS, routes=_stacked), "would get around"),
        (replace(TEAMS, routes=_shared), "would get around"),
        (replace(TEAMS, routes=_socket), "can't be a WebSocket"),
        (replace(TEAMS, routes=_no_index), "needs a page at '/'"),
        (replace(TEAMS, routes=_twice), "Conflicting routes"),
    ],
)
async def test_a_mistake_stops_the_app_at_startup(
    tmp_path: Path, pages: AdminPages | tuple[AdminPages, ...], message: str
) -> None:
    given = pages if isinstance(pages, tuple) else (pages,)
    with pytest.raises(StartupError, match=re.escape(message)):
        App(_options(tmp_path, AdminPackage(pages=given)))


async def test_the_names_of_the_panels_own_pages_are_taken(tmp_path: Path) -> None:
    app = App(_options(tmp_path, AdminPackage()))
    taken = set()
    for entry in app.route_entries():
        if entry.name.startswith("admin."):
            taken.add(entry.name.split(".")[1])
            first = entry.uri.removeprefix("/admin").strip("/").split("/")[0]
            if first and not first.startswith(("{", "_")):
                taken.add(first)
    assert len(taken) > 10
    for name in taken:
        with pytest.raises(StartupError, match="is taken by the panel"):
            App(_options(tmp_path, AdminPackage(pages=(replace(TEAMS, name=name),))))


@pytest.mark.docs
async def test_the_example_in_the_readme_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    section = README.read_text(encoding="utf-8").split("## Add your own pages\n")[1]
    code, template, turned_on = re.findall(r"```\w+\n(.*?)```", section, re.DOTALL)[:3]
    (tmp_path / "greeting.py").write_text(code, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "greeting", raising=False)
    given: dict[str, Any] = {"AdminPackage": AdminPackage}
    exec(turned_on, given)  # noqa: S102 - our own README
    panel = eval(turned_on.strip().splitlines()[-1], given)  # noqa: S307
    (tmp_path / "views").mkdir()
    (tmp_path / "views" / "greeting.html").write_text(template, encoding="utf-8")
    options = replace(
        app_options(replace(panel, can_enter=anyone, can_operate=anyone)),
        views_path=str(tmp_path / "views"),
        cache_stores={"default": MemoryStore()},
    )
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.acting_as(ada)
        with client.without_csrf():
            (await client.get("/admin/greeting")).assert_ok()
            saved = await client.post("/admin/greeting", data={"greeting": "Good morning"})
            saved.assert_redirect("/admin/greeting")
            shown = await client.get("/admin/greeting")
            shown.assert_see('value="Good morning"').assert_see_text("The greeting was saved.")
            history = await client.get("/admin/history")
            history.assert_see_text("Changed the greeting").assert_see_text("Greeting Home")
