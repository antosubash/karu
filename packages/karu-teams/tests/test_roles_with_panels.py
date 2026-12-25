"""``can()`` as the rule of the admin panel and of the page builder."""

from __future__ import annotations

from karu_admin import AdminPackage, Resource
from karu_pages import PagesPackage
from teams_app import Browser, Permission, User, add_user, app_options

from karu_teams import Role, TeamsPackage, can, grant_role, revoke_role

ROLES = (
    Role("support", "admin:enter"),
    Role("operator", "admin:enter", Permission.OPERATE),
    Role("editor", Permission.EDIT_PAGES),
)


async def test_roles_open_the_admin_panel_and_its_pages_for_operators(database: str) -> None:
    admin = AdminPackage(
        resources=(Resource(User, can_edit=can("admin:enter")),),
        can_enter=can("admin:enter"),
        can_operate=can(Permission.OPERATE),
    )
    options = app_options(TeamsPackage(roles=ROLES), admin, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        ada, boss = await add_user(), await add_user("boss@example.com")
        client.acting_as(ada)
        (await client.get("/admin")).assert_forbidden()
        await grant_role(ada, "support")
        (await client.get("/admin")).assert_ok()
        (await client.get("/admin/cache")).assert_forbidden()

        # The panel asks the rule about the owner of an account too, and guards an operator's.
        other = await add_user("eve@example.com")
        (await client.get(f"/admin/data/users/edit/{other.id}")).assert_ok()
        await grant_role(boss, "operator")
        (await client.get(f"/admin/data/users/edit/{boss.id}")).assert_forbidden()

        await grant_role(ada, "operator")
        (await client.get("/admin/cache")).assert_ok()
        await revoke_role(ada, "operator")
        (await client.get("/admin/cache")).assert_forbidden()


async def test_a_role_opens_the_page_builder(database: str) -> None:
    pages = PagesPackage(can_edit=can(Permission.EDIT_PAGES))
    options = app_options(TeamsPackage(roles=ROLES), pages, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        ada = await add_user()
        client.acting_as(ada)
        (await client.get("/builder")).assert_forbidden()
        await grant_role(ada, "editor")
        (await client.get("/builder")).assert_ok()
        await revoke_role(ada, "editor")
        (await client.get("/builder")).assert_forbidden()
