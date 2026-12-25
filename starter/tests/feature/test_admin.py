"""Feature tests for the admin panel that ``app/bootstrap.py`` turns on."""

from __future__ import annotations

from app.database.factories import NoteFactory, UserFactory
from karu import db
from karu.dates import now
from karu.testing import TestClient


async def test_lets_in_only_the_people_who_were_granted(client: TestClient) -> None:
    async with client.refresh_database():
        member = await UserFactory().create(email="ada@example.com", email_verified_at=now())
        other = await UserFactory().create()
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()

        client.acting_as(other)
        (await client.get("/admin")).assert_forbidden()
        client.acting_as(member)
        (await client.get("/admin")).assert_ok()


async def test_sends_a_guest_to_its_own_sign_in_page(client: TestClient) -> None:
    async with client.refresh_database():
        answer = await client.get("/admin", headers={"Accept": "text/html"})
        answer.assert_redirect("/admin/login")
        (await client.get("/admin/login")).assert_redirect("/admin/setup")
        (await client.get("/admin/setup")).assert_ok().assert_see("karu admin:setup")
        member = await UserFactory().create(email="ada@example.com", email_verified_at=now())
        (await client.command().run("admin:grant", member.email)).assert_success()
        (await client.get("/admin/login")).assert_ok()
        (await client.get("/admin/setup")).assert_not_found()


async def test_shows_notes_and_users_without_secrets(client: TestClient) -> None:
    async with client.refresh_database():
        member = await UserFactory().create(
            email="ada@example.com",
            email_verified_at=now(),
            password="a-secret-hash",
            remember_token_hash="another-secret-hash",
        )
        await NoteFactory().create(title="Buy milk")
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()
        client.acting_as(member)

        (await client.get("/admin/data/notes")).assert_ok().assert_see("Buy milk")
        users = (await client.get("/admin/data/users")).assert_ok().assert_see("ada@example.com")
        record = (await client.get(f"/admin/data/users/show/{member.id}")).assert_ok()
        for page in (users, record):
            assert "a-secret-hash" not in page.text
            assert "another-secret-hash" not in page.text


async def test_adds_changes_and_deletes_a_note_under_the_apps_rules(client: TestClient) -> None:
    async with client.refresh_database():
        member = await UserFactory().create(email="ada@example.com", email_verified_at=now())
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()
        client.acting_as(member)
        new = "/admin/data/notes/new"

        with client.without_csrf():
            for refused in ({"title": "x" * 121}, {"title": " "}):
                (await client.post(new, data=refused)).assert_status(422)
            (await client.post(new, data={"title": "Buy milk"})).assert_redirect()
            note = (await db.table("notes").get())[0]
            edit = f"/admin/data/notes/edit/{note['id']}"
            (await client.post(edit, data={"title": "Buy bread", "body": ""})).assert_redirect()
            assert (await db.table("notes").get())[0]["title"] == "Buy bread"
            (await client.post(f"/admin/data/notes/delete/{note['id']}")).assert_redirect()
        assert await db.table("notes").get() == []


async def test_shows_failed_jobs_to_admins_only(client: TestClient) -> None:
    async with client.refresh_database():
        member = await UserFactory().create(email="ada@example.com", email_verified_at=now())
        other = await UserFactory().create()
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()

        client.acting_as(other)
        (await client.get("/admin/jobs")).assert_forbidden()
        client.acting_as(member)
        (await client.get("/admin/jobs")).assert_ok()
        (await client.get("/admin/schedule")).assert_ok().assert_see("admin:prune-history")
