"""Records of teams in the admin panel: names for the teams, and a list to choose one from."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db, orm
from karu_admin import AdminPackage, Resource, anyone
from panel_app import BOTH, open_panel
from teams_app import Browser, Permission, add_user
from teams_models import Project, add_project

from karu_teams import Team, can, create_team
from karu_teams.admin import teams_pages


def _panel(**settings: Any) -> AdminPackage:
    projects = Resource(
        Project,
        can_view=anyone,
        can_create=anyone,
        can_edit=anyone,
    )
    return AdminPackage(
        resources=(projects,),
        pages=teams_pages(),
        can_enter=anyone,
        **settings,
    )


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    panel = _panel(can_operate=can(Permission.OPERATE))
    async with open_panel(database, BOTH, panel) as (browser, _boss):
        yield browser


async def _team(name: str) -> Team:
    return await create_team(await add_user(f"olga@{name.lower()}.example"), name)


async def _teams_of_projects() -> dict[str, str]:
    async with db.session(read_only=True) as session:
        with orm.all_tenants():
            found = await session.execute(sa.select(Project.name, Project.team_id))
    return {name: team for name, team in found}


async def test_the_list_and_the_record_name_the_team(client: Browser) -> None:
    acme = await _team("Acme")
    project = await add_project(acme, "Roof")
    listed = (await client.get("/admin/data/projects")).assert_ok()
    listed.assert_see_text_in_order(["Roof", "Acme"]).assert_dont_see(acme.id)
    listed.assert_see_text("Team").assert_dont_see_text("Team id")
    shown = (await client.get(f"/admin/data/projects/show/{project.id}")).assert_ok()
    shown.assert_see_text("Acme").assert_dont_see(acme.id)


async def test_a_search_finds_records_by_the_name_of_their_team(client: Browser) -> None:
    await add_project(await _team("Acme"), "Roof")
    await add_project(await _team("Bolt"), "Door")
    # The ids of teams are searched as text too. They have no "o" or "l", so none holds this term.
    page = (await client.get("/admin/data/projects?q=bolt")).assert_ok()
    page.assert_see_text("Door").assert_dont_see_text("Roof")


async def test_a_new_record_takes_its_team_from_a_list(client: Browser) -> None:
    acme, bolt = await _team("Acme"), await _team("Bolt")
    form = (await client.get("/admin/data/projects/new")).assert_ok()
    form.assert_see(f'<option value="{acme.id}"').assert_see(f'<option value="{bolt.id}"')
    saved = await client.post("/admin/data/projects/new", data={"team_id": bolt.id, "name": "Roof"})
    saved.assert_status(303)
    assert await _teams_of_projects() == {"Roof": bolt.id}


async def test_a_team_that_does_not_exist_is_refused_at_its_field(client: Browser) -> None:
    await _team("Acme")
    sent = {"team_id": "0" * 26, "name": "Roof"}
    page = (await client.post("/admin/data/projects/new", data=sent)).assert_status(422)
    page.assert_see('id="field-team_id-problem"')
    assert await _teams_of_projects() == {}


async def test_who_may_not_see_teams_learns_no_names(database: str) -> None:
    """The names show to those whom the pages about teams let in, and to nobody else."""
    panel = _panel()  # nobody may operate
    async with open_panel(database, BOTH, panel) as (client, _boss):
        acme = await _team("Acme")
        await add_project(acme, "Roof")
        listed = (await client.get("/admin/data/projects")).assert_ok()
        listed.assert_see_text("Roof").assert_see(acme.id).assert_dont_see_text("Acme")
        form = (await client.get("/admin/data/projects/new")).assert_ok()
        form.assert_dont_see(acme.id)


async def test_the_page_of_a_team_shows_its_id(client: Browser) -> None:
    """For when there are too many teams to list them."""
    acme = await _team("Acme")
    (await client.get(f"/admin/teams/{acme.slug}")).assert_ok().assert_see_text(acme.id)
