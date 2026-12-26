"""The package's shape, and what an app needs for it."""

from __future__ import annotations

from dataclasses import replace

import pytest
from karu import StartupError
from karu.auth import allows
from karu.testing.contracts import contract_package
from member_app import PAGES
from teams_app import ROLES, STAFF, Browser, add_user, app_options

from karu_teams import Role, TeamsPackage, can, grant_role, roles_of


@pytest.mark.parametrize("package", [TeamsPackage(), TeamsPackage(roles=ROLES), PAGES])
async def test_the_package_follows_the_standard(package: TeamsPackage, database: str) -> None:
    await contract_package(package, env={"DB_URL": database})


async def test_an_app_with_roles_needs_users() -> None:
    with pytest.raises(StartupError, match="needs to know the app's users"):
        async with Browser(replace(app_options(), users=None)):
            pass


async def test_the_package_works_without_options() -> None:
    options = replace(app_options(TeamsPackage()), users=None)
    async with Browser(options) as client, client.refresh_database():
        listed = (await client.command().run("teams:roles")).assert_success()
        assert "Nobody has a role yet" in listed.output
        assert await roles_of(object()) == ()


@pytest.mark.parametrize(
    ("roles", "problem"),
    [
        ((STAFF, Role("staff", "pages:edit")), "two roles with the name 'staff'"),
        (("staff",), "Expected a Role"),
        (STAFF, "Pass the roles as a tuple"),
    ],
)
async def test_wrong_roles_stop_the_app(roles: object, problem: str) -> None:
    package = TeamsPackage(roles=roles)  # ty: ignore[invalid-argument-type]
    with pytest.raises(StartupError, match=problem):
        async with Browser(app_options(package)):
            pass


async def test_two_apps_have_their_own_roles() -> None:
    """One ``Ability`` serves both, because it asks the app that is running."""
    refund = can("orders:refund")
    clerk = TeamsPackage(roles=(Role("staff"), Role("clerk", "orders:refund")))
    async with Browser(app_options()) as first, first.refresh_database():
        user = await add_user()
        await grant_role(user, "staff")
        assert await allows(refund, user=user)
    async with Browser(app_options(clerk)) as second, second.refresh_database():
        user = await add_user()
        await grant_role(user, "staff")
        assert not await allows(refund, user=user)


async def test_an_app_without_the_package_is_told() -> None:
    async with Browser(replace(app_options(), packages=())) as client, client.refresh_database():
        user = await add_user()
        with pytest.raises(LookupError, match=r"add TeamsPackage\(roles=...\)"):
            await allows(can("orders:refund"), user=user)
