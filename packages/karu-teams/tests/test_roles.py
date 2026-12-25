"""Roles, who has them, and what they allow."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from karu import db
from karu.auth import (
    ApiToken,
    Authenticate,
    RequireTokenScopes,
    allows,
    api_token,
    authorize,
    check_ability,
    via,
    with_user,
)
from karu.middleware import MiddlewareStacks
from karu.options import Routes
from karu.routing import Router
from karu.session import EncryptCookies, StartSession
from karu.testing import postgres_schema
from karu.web import Request, Response, text
from teams_app import EDITOR, OWNER, STAFF, Browser, Permission, User, add_user, app_options

from karu_teams import Role, TeamsPackage, can, grant_role, revoke_role, roles_of
from karu_teams.access import grants


class RoleName(StrEnum):
    STAFF = "staff"


def test_a_role_has_a_name_permissions_and_a_label() -> None:
    role = Role("staff", "a", "b", "a", label="Staff")
    assert (role.name, role.permissions, role.label) == ("staff", ("a", "b"), "Staff")
    assert role == Role("staff", "a", "b", label="Staff")
    assert role.allows("a")
    assert not role.allows("c")
    assert Role("owner", "*").allows("c")
    assert Role("guest").permissions == ()


def test_members_of_an_enum_are_stored_as_text() -> None:
    role = Role(RoleName.STAFF, Permission.REFUND)
    assert type(role.name) is str
    assert [type(p) for p in role.permissions] == [str]


@pytest.mark.parametrize("name", ["", " ", "*", "two words", "-x", "x" * 65, "é", "a\n", "posts:*"])
def test_a_name_that_could_not_work_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="can't be the name of a role"):
        Role(name)
    with pytest.raises(ValueError, match="can't be the name of a permission"):
        can(name)
    if name != "*":
        with pytest.raises(ValueError, match="can't be the name of a permission"):
            Role("staff", name)


def test_a_list_of_permissions_is_refused() -> None:
    wrong: Any = ["a", "b"]
    with pytest.raises(TypeError, match="is text, not list"):
        Role("staff", wrong)


async def test_nobody_has_a_role_by_default(client: Browser) -> None:
    user = await add_user()
    assert await roles_of(user) == ()
    assert not await allows(can("orders:refund"), user=user)


async def test_a_role_gives_its_permissions_and_no_others(client: Browser) -> None:
    ada, eve = await add_user(), await add_user("eve@example.com")
    await grant_role(ada, "staff")
    assert await roles_of(ada) == (STAFF,)
    assert await allows(can("orders:refund"), user=ada)
    assert not await allows(can("pages:edit"), user=ada)
    assert await roles_of(eve) == ()
    assert not await allows(can("orders:refund"), user=eve)


async def test_a_user_can_have_several_roles(client: Browser) -> None:
    user = await add_user()
    await grant_role(user, "editor")
    await grant_role(user, "staff")
    assert await roles_of(user) == (STAFF, EDITOR)  # in the order of the app
    assert await allows(can("pages:edit"), user=user)
    assert await allows(can("orders:refund"), user=user)
    assert await revoke_role(user, "staff")
    assert await roles_of(user) == (EDITOR,)


async def test_enum_members_name_roles_and_permissions(client: Browser) -> None:
    user = await add_user()
    await grant_role(user, RoleName.STAFF)
    assert await allows(can(Permission.REFUND), user=user)
    assert await revoke_role(user, RoleName.STAFF)


async def test_the_star_gives_every_permission_that_a_role_names(client: Browser) -> None:
    user = await add_user()
    await grant_role(user, "owner")
    assert await roles_of(user) == (OWNER,)
    for permission in ("orders:refund", "pages:edit", "app:close"):
        assert await allows(can(permission), user=user)


async def test_an_unknown_permission_raises_for_everyone(client: Browser) -> None:
    """Also for the owner, whose ``"*"`` would hide the typo."""
    owner, user = await add_user(), await add_user("eve@example.com")
    await grant_role(owner, "owner")
    token = ApiToken("1", "ci", ("*",))
    for current in (owner, user, token):
        with pytest.raises(ValueError, match="No role names the permission 'orders:refnud'"):
            await allows(can("orders:refnud"), user=current)


async def test_a_guest_gets_a_plain_no_for_an_unknown_permission(client: Browser) -> None:
    """As the README says: an ``Ability`` doesn't ask its rule about a guest."""
    async with client.app.scope():
        assert not await allows(can("orders:refnud"))


async def test_an_unknown_role_raises(client: Browser) -> None:
    user = await add_user()
    for change in (grant_role, revoke_role):
        with pytest.raises(ValueError, match=r"no role 'stuff' in this app\. Its roles: staff, ed"):
            await change(user, "stuff")


async def test_a_change_in_the_same_unit_of_work_is_seen(client: Browser) -> None:
    refund, user = can("orders:refund"), await add_user()
    async with client.app.scope():
        with with_user(user):
            assert not await allows(refund)
            await grant_role(user, "staff")
            assert await allows(refund)
            assert await revoke_role(user, "staff")
            assert not await allows(refund)


async def test_a_grant_that_is_rolled_back_gives_nothing(client: Browser) -> None:
    refund, user = can("orders:refund"), await add_user()
    with pytest.raises(RuntimeError, match="undo"):
        async with db.transaction():
            await grant_role(user, "staff")
            assert await allows(refund, user=user)
            raise RuntimeError("undo")
    assert not await allows(refund, user=user)


async def test_granting_and_revoking_twice_is_harmless(client: Browser) -> None:
    user = await add_user()
    await grant_role(user, "staff")
    await grant_role(user, "staff")
    assert len(await grants()) == 1
    assert await revoke_role(user, "staff")
    assert not await revoke_role(user, "staff")
    assert await grants() == []


@pytest.mark.parametrize("kind", ["sqlite", "postgresql"])
async def test_grants_at_the_same_moment_do_not_collide(kind: str, tmp_path: Path) -> None:
    """On a file, because SQLite in memory has a single connection."""

    async def grant_together(url: str) -> None:
        # Without refresh_database(), whose one transaction would put the grants in a row.
        async with Browser(app_options(DB_URL=url)) as client:
            (await client.command().run("migrate")).assert_success()
            async with client.app.scope():
                user = await add_user()

            async def grant() -> None:
                async with client.app.scope():
                    await grant_role(user, "staff")

            await asyncio.gather(*(grant() for _ in range(8)))
            async with client.app.scope():
                assert [grant.role for grant in await grants()] == ["staff"]
                assert await roles_of(user) == (STAFF,)

    if kind == "sqlite":
        await grant_together(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
        return
    async with postgres_schema() as url:
        await grant_together(url)


async def test_a_role_that_the_code_dropped_gives_nothing(database: str) -> None:
    fewer = TeamsPackage(roles=(Role("viewer", "orders:refund"),))
    async with Browser(app_options(fewer, DB_URL=database)) as client, client.refresh_database():
        user = await add_user()
        await grant_role(user, "viewer")
        await db.table("teams_roles").update({"role": "staff"})
        assert await roles_of(user) == ()
        assert not await allows(can("orders:refund"), user=user)
        assert await revoke_role(user, "staff")  # it can still be cleaned up
        with pytest.raises(ValueError, match="no role 'staff'"):
            await revoke_role(user, "staff")


async def test_a_rule_can_be_asked_about_a_record(client: Browser) -> None:
    """The admin panel passes the record after the user."""
    user = await add_user()
    await grant_role(user, "staff")
    assert (await check_ability(can("orders:refund"), object(), user=user)).allowed


async def _refund(request: Request) -> Response:
    del request
    await authorize(can(Permission.REFUND))
    return text("refunded")


def _routes(router: Router) -> None:
    router.middleware(Authenticate()).get("/refund", _refund).name("refund")
    router.middleware(via(api_token)).get("/token", _refund).name("token")
    scoped = router.middleware(via(api_token), RequireTokenScopes("orders"))
    scoped.get("/scoped", _refund).name("scoped")


def _middleware(stacks: MiddlewareStacks) -> None:
    stacks.web.append(EncryptCookies(), StartSession())


async def test_a_handler_asks_with_authorize(database: str) -> None:
    options = replace(
        app_options(DB_URL=database), routes=Routes(web=_routes), middleware=_middleware
    )
    async with Browser(options) as client, client.refresh_database():
        user: User = await add_user()
        client.acting_as(user)
        (await client.get("/refund")).assert_forbidden()
        await grant_role(user, "staff")
        (await client.get("/refund")).assert_ok().assert_see("refunded")
        await revoke_role(user, "staff")
        (await client.get("/refund")).assert_forbidden()


async def test_scopes_of_a_token_count_beside_the_roles_of_its_user() -> None:
    options = replace(app_options(), routes=Routes(web=_routes))
    async with Browser(options) as client, client.refresh_database():
        user = await add_user()
        await grant_role(user, "staff")
        with client.acting_as(user, scopes=["other"]):
            (await client.get("/token")).assert_ok()  # roles alone don't look at the scopes
            (await client.get("/scoped")).assert_forbidden()
        with client.acting_as(user, scopes=["orders"]):
            (await client.get("/scoped")).assert_ok()
            await revoke_role(user, "staff")
            (await client.get("/scoped")).assert_forbidden()
        with client.acting_as(ApiToken("1", "ci", ("*",))):
            (await client.get("/token")).assert_forbidden()
