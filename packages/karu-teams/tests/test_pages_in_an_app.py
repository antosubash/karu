"""The pages in another language, and with a layout of the app as the README shows it."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from karu import App
from karu.auth import Authenticate
from karu.i18n._check import collect, read_po
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.view import view
from karu.web import Request, Response
from member_app import PAGES, filled_team, open_pages
from teams_app import Browser, add_user
from teams_models import routes, team_options

import karu_teams
from karu_teams import InTeam, create_team, current_team

ROOT = Path(karu_teams.__file__).parent
README = (ROOT.parents[1] / "README.md").read_text(encoding="utf-8")


def test_every_text_is_in_spanish() -> None:
    app = App(replace(team_options(PAGES), views_path=str(ROOT / "views")))
    domains, found = collect(ROOT, app.views)
    assert found.unreadable == []
    catalog = read_po(ROOT / "locales/es/LC_MESSAGES/messages.po")
    done = {
        message.id if isinstance(message.id, str) else message.id[0]
        for message in catalog
        if message.string and (isinstance(message.string, str) or all(message.string))
    }
    assert {message.msgid for message in domains["messages"]} - done == set()


async def test_the_pages_in_spanish(database: str, tmp_path: Path) -> None:
    folder = tmp_path / "es" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    (folder / "messages.po").write_text('msgid ""\nmsgstr ""\n')
    async with open_pages(database, locales=tmp_path) as client:
        team, users = await filled_team()
        with client.acting_as(users["olga"]):
            path = f"/teams/{team.slug}/members"
            page = await client.get(path, headers={"accept-language": "es"})
        page.assert_ok().assert_see('<html lang="es"').assert_see_text("Invitar a alguien")
        page.assert_see_text("Propietario").assert_dont_see("Invite someone")


def _snippet(heading: str, language: str) -> str:
    section = README.split(f"### {heading}\n", 1)[1]
    return section.split(f"```{language}\n", 1)[1].split("```", 1)[0]


@pytest.mark.docs
async def test_the_layout_and_the_menu_of_the_readme(database: str, tmp_path: Path) -> None:
    app = scaffold_app("shop", dest_dir=tmp_path, jinja=True)
    views = app / "resources" / "views"
    (views / "vendor" / "teams").mkdir(parents=True)
    layout = _snippet("In your own layout", "jinja")
    (views / "vendor" / "teams" / "layout.html").write_text(layout, encoding="utf-8")
    base = views / "layouts" / "base.html"
    menu = _snippet("Show the current team in your layout", "jinja")
    text = base.read_text(encoding="utf-8")
    assert "  </header>" in text
    base.write_text(text.replace("  </header>", menu + "  </header>"), encoding="utf-8")
    (views / "roof.html").write_text(
        '{% extends "layouts/base.html" %}{% block content %}Roof{% endblock %}', encoding="utf-8"
    )
    code: dict[str, type] = {}
    exec(_snippet("Show the current team in your layout", "python"), code)  # noqa: S102
    share_teams = code["ShareTeams"]

    async def roof(_request: Request) -> Response:
        return view("roof", {"team": current_team()})

    options = team_options(PAGES, DB_URL=database)

    def with_roof(router: Router) -> None:
        routes(router)
        inside = router.middleware(Authenticate(), InTeam(), share_teams())
        inside.get("/teams/{team}/roof", roof)

    options = replace(options, views_path=str(views), routes=replace(options.routes, web=with_roof))
    async with Browser(options) as client, client.refresh_database():
        user = await add_user()
        team = await create_team(user, "Blue")
        await create_team(user, "Red")
        with client.acting_as(user):
            for page in ("roof", "members", "settings"):
                answer = (await client.get(f"/teams/{team.slug}/{page}")).assert_ok()
                assert re.search(r'aria-current="true">Blue</a>', answer.text)
                answer.assert_see(f'href="/teams/{team.slug}/projects"').assert_see(">Red</a>")
                answer.assert_see('<header class="top">')
                assert answer.text.count("<main") == 1
            answer.assert_see("<title>Settings · Blue").assert_see("/vendor/teams/teams.css?v=")
