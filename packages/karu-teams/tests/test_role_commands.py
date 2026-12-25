"""``teams:grant``, ``teams:revoke`` and ``teams:roles``."""

from __future__ import annotations

import pytest
from karu import db
from sqlalchemy import delete, update
from teams_app import EDITOR, STAFF, Browser, User, add_user

from karu_teams import grant_role, roles_of
from karu_teams.access import grants


def _words(output: str) -> str:
    return " ".join(output.split())


async def test_grant_and_revoke(client: Browser) -> None:
    ada = await add_user()
    for _ in range(2):  # the second time changes nothing
        done = await client.command().run("teams:grant", " Ada@example.com ", "staff")
        assert "has the role staff" in done.assert_success().output
    assert await roles_of(ada) == (STAFF,)
    (await client.command().run("teams:revoke", "ada@example.com", "staff")).assert_success()
    assert await roles_of(ada) == ()
    again = await client.command().run("teams:revoke", "ada@example.com", "staff")
    assert again.exit_code == 1
    assert "did not have the role staff" in again.output


@pytest.mark.parametrize("command", ["teams:grant", "teams:revoke"])
@pytest.mark.parametrize(
    ("email", "role", "problem"),
    [
        ("ada@example.com", "stuff", "There is no role 'stuff' in this app"),
        ("eve@example.com", "staff", "No user has the address eve@example.com"),
    ],
)
async def test_a_typo_is_told(
    client: Browser, command: str, email: str, role: str, problem: str
) -> None:
    await add_user()
    done = await client.command().run(command, email, role)
    assert done.exit_code == 1
    assert problem in _words(done.output)


@pytest.mark.parametrize("command", ["teams:grant", "teams:revoke"])
async def test_commands_say_what_they_need(client: Browser, command: str) -> None:
    assert (await client.command().run(command, "ada@example.com")).exit_code == 2


@pytest.mark.parametrize(("answer", "given"), [("y", True), ("n", False), ("", False)])
async def test_grant_asks_about_an_address_that_was_never_verified(
    client: Browser, answer: str, given: bool
) -> None:
    """Anyone could have signed up with it."""
    ada = await add_user(is_verified=False)
    done = await client.command().answer(answer).run("teams:grant", ada.email, "staff")
    assert "never proved" in _words(done.output)
    assert done.exit_code == (0 if given else 1)
    assert bool(await roles_of(ada)) is given


async def test_roles_lists_who_has_which(client: Browser) -> None:
    assert "Nobody has a role yet" in (await client.command().run("teams:roles")).output
    ada, gone = await add_user(), await add_user("eve@example.com")
    await grant_role(ada, STAFF.name)
    await grant_role(ada, EDITOR.name)
    await grant_role(gone, EDITOR.name)
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == gone.id))
    await (
        db.table("teams_roles")
        .where("role", "staff")
        .where("user_id", str(ada.id))
        .update({"role": "old"})
    )
    output = (await client.command().run("teams:roles")).assert_success().output
    lines = [_words(line) for line in output.splitlines()]
    assert any("ada@example.com" in li and "old" in li and "no such role" in li for li in lines)
    assert any("ada@example.com" in li and "editor" in li and "yes" in li for li in lines)
    assert any("eve@example.com" in li and "no such account" in li for li in lines)


async def _delete(user: User) -> None:
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == user.id))


async def test_a_role_of_a_deleted_account_can_be_revoked(client: Browser) -> None:
    ada, eve = await add_user("Ada@example.com"), await add_user("eve@example.com")
    for user in (ada, eve):
        await grant_role(user, "staff")
    await grant_role(ada, "editor")
    await _delete(ada)
    done = await client.command().run("teams:revoke", "ada@example.com", "staff")
    assert "no longer has the role staff" in done.assert_success().output
    assert [(g.email, g.role) for g in await grants()] == [
        ("eve@example.com", "staff"),
        ("Ada@example.com", "editor"),
    ]
    again = await client.command().run("teams:revoke", "ada@example.com", "staff")
    assert again.exit_code == 1
    assert "No user has the address" in _words(again.output)


@pytest.mark.parametrize("role", ["staff", "old"])
async def test_revoke_finds_a_deleted_account_and_a_new_one_with_its_address(
    client: Browser, role: str
) -> None:
    ada, other = await add_user(), await add_user("eve@example.com")
    await grant_role(ada, "staff")
    await db.table("teams_roles").update({"role": role})  # "old" is not in the code any more
    await _delete(ada)
    client.travel(60)
    again = await add_user()
    assert await roles_of(again) == ()
    if role == "staff":
        await grant_role(again, role)
    await grant_role(other, "staff")
    (await client.command().run("teams:revoke", ada.email, role)).assert_success()
    assert [grant.email for grant in await grants()] == ["eve@example.com"]


async def test_revoke_leaves_someone_alone_who_only_had_the_address(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    async with db.session() as session:
        await session.execute(update(User).values(email="new@example.com"))
    await add_user()  # someone else, with the old address of Ada
    done = await client.command().run("teams:revoke", "ada@example.com", "staff")
    assert done.exit_code == 1
    assert await roles_of(ada) == (STAFF,)
    assert "new@example.com" in (await client.command().run("teams:roles")).output
    (await client.command().run("teams:revoke", "new@example.com", "staff")).assert_success()
    assert await grants() == []


async def test_roles_shows_the_label(client: Browser) -> None:
    await grant_role(await add_user(), "staff")
    assert "Staff (staff)" in (await client.command().run("teams:roles")).output
