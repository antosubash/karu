"""The app with the admin panel, and the pages of teams and roles in it."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace

from karu import Options, db
from karu_admin import AdminPackage, anyone
from karu_admin.models import AdminChange
from sqlalchemy import select
from teams_app import ROLES, Browser, Permission, User, add_user
from teams_models import TEAM_ROLES, team_options

from karu_teams import TeamsPackage, can, grant_role
from karu_teams.accounts import account_of
from karu_teams.admin import teams_pages

BOTH = TeamsPackage(roles=ROLES, team_roles=TEAM_ROLES)


def panel_options(
    package: TeamsPackage = BOTH, panel: AdminPackage | None = None, **settings: str
) -> Options:
    """The app with the panel. Whoever has the role "staff" is an operator."""
    panel = panel or AdminPackage(
        pages=teams_pages(), can_enter=anyone, can_operate=can(Permission.OPERATE)
    )
    options = team_options(package, **settings)
    return replace(options, packages=(*options.packages, panel))


@asynccontextmanager
async def open_panel(
    database: str, package: TeamsPackage = BOTH, panel: AdminPackage | None = None, **settings: str
) -> AsyncGenerator[tuple[Browser, User]]:
    """The app with an operator signed in, who isn't in any team."""
    options = panel_options(package, panel, DB_URL=database, **settings)
    async with Browser(options) as client, client.refresh_database():
        boss = await add_user("boss@example.com")
        if package.roles:
            await grant_role(boss, "staff")
        client.acting_as(boss)
        with client.without_csrf():
            yield client, boss


async def history() -> list[tuple[str, str, str | None]]:
    """What the panel remembers: what was done, to what, and which fields changed."""
    async with db.session() as session:
        found = await session.scalars(select(AdminChange).order_by(AdminChange.id))
        return [(change.action, change.target, change.fields) for change in found]


async def about(user: User, **more: str) -> dict[str, str]:
    """Return what a form about this account sends, as the page puts it there."""
    account = await account_of(user)
    assert account is not None
    return {"user": account.user_id, "since": account.created_at or "", **more}
