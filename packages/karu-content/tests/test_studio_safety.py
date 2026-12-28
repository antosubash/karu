"""Signing in to the studio, and what entries, revisions and files may do."""

from __future__ import annotations

import asyncio
import gc
import re
import time
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    csrf_from,
    sign_in,
)
from karu import Routes, db
from karu.routing import Router
from karu.testing import MailFake, postgres_schema
from karu.web import Request, Response, html

from karu_content import (
    Collection,
    ContentEntry,
    ContentPackage,
    ContentSnapshot,
    ContentTag,
    Field,
    NewsletterIssue,
    Subscriber,
    anyone,
    dispatch_issue,
    render_markdown,
    restore_batch,
    restore_snapshot,
    run_scheduled_publications,
    snapshot_all_entries,
    strip_markdown,
)
from karu_content.handlers import entries


async def test_one_network_cannot_try_account_after_account() -> None:
    app = app_options(ContentPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        user = await create_user(client)
        token = csrf_from((await client.get("/content-studio/login")).text)
        for number in range(21):
            form = {"_token": token, "email": f"user{number}@example.com", "password": "x"}
            # Being signed in doesn't start the limit again.
            with client.acting_as(user) if number % 2 else nullcontext():
                tried = await client.post("/content-studio/login", data=form)
            assert (tried.status_code == 429) is (number == 20)


@pytest.mark.parametrize("part", ["[a](", "[a](b", "`a`", "[a](/b)", "**a", "[a]((b)", "("])
def test_long_text_renders_in_a_moment(part: str) -> None:
    def seconds(length: int) -> float:
        text = part * (length // len(part))
        gc.disable()  # a collection also goes through all that earlier tests left in memory
        try:
            started = time.process_time()  # not the time the other test workers take
            render_markdown(text)
            strip_markdown(text)
            return time.process_time() - started
        finally:
            gc.enable()

    # Ten times the text takes about ten times as long, also when coverage slows every line.
    # A quadratic parser would take a hundred times as long.
    short = seconds(15_000)
    assert seconds(150_000) < 30 * short + 0.5


def test_links_keep_pairs_of_parentheses_in_their_address() -> None:
    html = render_markdown("[Karu](https://example.com/a_(b)) and `c` in [`d`](/e) (f)")
    assert html == (
        '<p><a href="https://example.com/a_(b)" target="_blank" rel="noopener noreferrer">Karu</a>'
        ' and <code>c</code> in <a href="/e"><code>d</code></a> (f)</p>'
    )
    assert strip_markdown("[Karu](/a_(b))") == "Karu (/a_(b))"


def test_text_cannot_name_the_marks_of_the_renderer() -> None:
    assert render_markdown("`\x00CODE0\x00` \x00LINK3\x00") == "<p><code>CODE0</code> LINK3</p>"


async def test_unpublishing_cancels_a_planned_publication() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        planned = {"publish_at": "2025-01-01T00:00:00Z"}
        entry_id = await create_entry_via_studio(client, token, publish=False, extra=planned)
        await client.post(f"/content-studio/entries/{entry_id}/unpublish", data={"_token": token})
        async with client.app.scope():
            assert (await run_scheduled_publications()).published == ()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("deleted", [False, True])
async def test_a_restored_draft_keeps_only_a_publication_that_is_ahead(
    batch: bool, deleted: bool
) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        form = {"_token": token}
        ids = [
            await create_entry_via_studio(
                client, token, title=year, publish=False, extra={"publish_at": f"{year}-01-01"}
            )
            for year in ("2025", "9000")
        ]
        async with client.app.scope():
            batch_id, snapshots = await snapshot_all_entries()
        for entry_id in ids:
            action = "delete" if deleted else "publish"
            await client.post(f"/content-studio/entries/{entry_id}/{action}", data=form)
        async with client.app.scope():
            if batch:
                assert batch_id is not None
                await restore_batch(batch_id)
            else:
                for snapshot in snapshots:
                    await restore_snapshot(snapshot.id)
            assert (await run_scheduled_publications()).published == ()
            async with db.session() as session:
                entries = (await session.scalars(sa.select(ContentEntry))).all()
        planned = {entry.title: entry.publish_at for entry in entries}
        assert planned["2025"] is None
        # Published by hand meanwhile, the entry stays live, so there is nothing left to plan.
        assert (planned["9000"] is not None) is deleted


async def test_edits_at_the_same_moment_are_all_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    async with (
        postgres_schema() as url,
        Browser(app_options(extra_env={"DB_URL": url})) as client,
    ):
        (await client.command().run("migrate")).assert_success()
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, body_markdown="first")
        record = entries.record_snapshot

        async def record_slowly(*args: Any, **kwargs: Any) -> ContentSnapshot:
            await asyncio.sleep(0.2)
            return await record(*args, **kwargs)

        monkeypatch.setattr(entries, "record_snapshot", record_slowly)
        texts = {"one", "two", "three"}
        await asyncio.gather(
            *(
                client.post(
                    f"/content-studio/entries/{entry_id}",
                    data={"_token": token, "title": "Hello", "body_markdown": text},
                )
                for text in texts
            )
        )
        async with client.app.scope(), db.session(read_only=True) as session:
            live = set(await session.scalars(sa.select(ContentEntry.body_markdown)))
            earlier = set(await session.scalars(sa.select(ContentSnapshot.body_markdown)))
        assert live | earlier == {"first", *texts}


async def test_the_studio_takes_or_refuses_unusual_values() -> None:
    rating = Collection(
        "ratings",
        "Ratings",
        fields=(Field("stars", "Stars", kind="number"), Field("more", "More", kind="url")),
    )
    app = app_options(ContentPackage(can_edit=anyone, collections=(rating,)))
    async with Browser(app) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        form = {"_token": token, "title": "One", "action": "publish"}
        for field in ({"field_stars": "nan"}, {"field_stars": "1e999"}, {"field_more": "http://["}):
            refused = await client.post("/content-studio/entries", data=form | field)
            refused.assert_unprocessable()
        for name, value in (
            ("publish_at", "0001-01-01T00:00:00+14:00"),
            ("publish_at", "tomorrow 9am"),
            ("cover_image", "http://["),
            ("cover_image", "my photo.jpg"),
        ):
            refused = await client.post("/content-studio/entries", data=form | {name: value})
            refused.assert_unprocessable()
            assert 'class="kc-error"' in refused.text
        text = {"body_markdown": "[a](http://[)"}
        saved = await client.post("/content-studio/entries", data=form | text)
        assert saved.status_code == 303
        (await client.get("/ratings/one")).assert_ok()


async def test_an_issue_with_a_subject_on_two_lines_is_sent() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        async with db.session() as session:
            session.add(Subscriber(email="reader@example.com", status="confirmed"))
            issue = NewsletterIssue(subject="Two\r\nlines", body_markdown="Text")
            session.add(issue)
            await session.flush()
        with MailFake(client.app.mail) as mails:
            await dispatch_issue(issue.id)
        assert [mail.subject for mail in mails.sent_messages()] == ["Two lines"]


async def test_a_schedule_is_read_and_shown_in_the_app_timezone() -> None:
    from dataclasses import replace

    app = replace(
        app_options(),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, timezone="Asia/Kolkata")),
    )
    async with Browser(app) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        planned = {"publish_at": "9000-01-01T09:30"}
        entry_id = await create_entry_via_studio(client, token, publish=False, extra=planned)

        async def stored() -> datetime | None:
            async with client.app.scope(), db.session(read_only=True) as session:
                entry = await session.get_one(ContentEntry, entry_id)
                return entry.publish_at

        assert await stored() == datetime(9000, 1, 1, 4, 0, tzinfo=UTC)
        edit = await client.get(f"/content-studio/entries/{entry_id}/edit")
        assert 'type="datetime-local" name="publish_at" value="9000-01-01T09:30"' in edit.text
        assert "Scheduled for 9000-01-01 09:30 IST" in edit.text
        assert "Scheduled for 9000-01-01 09:30 IST" in (await client.get("/content-studio")).text

        form = {"_token": token, "title": "Hello Karu", "publish_at": "next week"}
        refused = await client.post(f"/content-studio/entries/{entry_id}", data=form)
        refused.assert_unprocessable()
        assert "“next week” is not a date and time in Asia/Kolkata." in refused.text
        assert await stored() == datetime(9000, 1, 1, 4, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "stored",
    [datetime(9000, 1, 1, 4, 0, 42, tzinfo=UTC), datetime(9999, 12, 31, 23, 59, tzinfo=UTC)],
)
async def test_saving_an_entry_keeps_the_schedule_nobody_touched(stored: datetime) -> None:
    app = app_options(extra_env={"APP_TIMEZONE": "Asia/Kolkata"})
    async with Browser(app) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, publish=False)
        async with client.app.scope(), db.session() as session:
            (await session.get_one(ContentEntry, entry_id)).publish_at = stored

        edit = await client.get(f"/content-studio/entries/{entry_id}/edit")
        shown = re.search(r'name="publish_at" value="([^"]*)"', edit.text)
        assert shown is not None
        form = {"_token": token, "title": "Hello Karu", "publish_at": shown[1]}
        saved = await client.post(f"/content-studio/entries/{entry_id}", data=form)
        assert saved.status_code == 303
        async with client.app.scope(), db.session(read_only=True) as session:
            assert (await session.get_one(ContentEntry, entry_id)).publish_at == stored


@pytest.mark.parametrize("action", ["publish", "snapshot", "newsletter", "visual", "unpublish"])
async def test_a_button_beside_an_entry_saves_the_form_first(action: str) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        live = action == "unpublish"
        entry_id = await create_entry_via_studio(client, token, publish=live)

        page = (await client.get(f"/content-studio/entries/{entry_id}/edit")).text
        first = re.search(r'<button type="submit" form="entry-form"[^>]*>', page)
        assert first is not None and 'value="save"' in first[0]
        assert f'name="action" value="{action}"' in page

        form = {"_token": token, "title": "New title", "action": action}
        done = await client.post(f"/content-studio/entries/{entry_id}", data=form)
        assert done.status_code == 303
        if action == "snapshot":
            assert "Snapshot saved." in (await client.get(done.headers["location"])).text
        async with client.app.scope(), db.session(read_only=True) as session:
            entry = await session.get_one(ContentEntry, entry_id)
            assert entry.title == "New title"
            assert entry.is_published is (action == "publish")
            if action == "newsletter":
                issue = (await session.scalars(sa.select(NewsletterIssue))).one()
                assert issue.subject == "New title"


async def test_unpublishing_works_when_the_form_cannot_be_saved() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token)
        form = {"_token": token, "title": "", "action": "unpublish"}
        refused = await client.post(f"/content-studio/entries/{entry_id}", data=form)
        refused.assert_unprocessable()
        assert "The entry is now a draft." in refused.text
        async with client.app.scope(), db.session(read_only=True) as session:
            assert not (await session.get_one(ContentEntry, entry_id)).is_published


async def test_preview_and_send_saves_the_issue_first() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            issue = NewsletterIssue(subject="Old subject", body_markdown="Text")
            session.add(issue)
            await session.flush()
        form = {"_token": token, "subject": "New subject", "action": "preview"}
        saved = await client.post(f"/content-studio/issues/{issue.id}", data=form)
        saved.assert_redirect(f"/content-studio/issues/{issue.id}")
        assert "New subject" in (await client.get(f"/content-studio/issues/{issue.id}")).text


async def test_a_studio_form_can_ask_for_its_token_after_signing_in_again() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        headers = {"accept": "application/json"}
        out = await client.get("/content-studio/session", headers=headers)
        assert out.status_code == 401
        token = await sign_in(client)
        answer = await client.get("/content-studio/session", headers=headers)
        assert answer.json() == {"csrf_token": token}


async def test_a_saved_form_tells_the_next_page_to_drop_its_draft_once() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        user = await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, publish=False)
        url = f"/content-studio/entries/{entry_id}/edit"
        dropped = f'data-kc-saved="kc-draft:{user.id}:entry:new:articles '
        assert dropped in (await client.get(url)).text
        assert "data-kc-saved" not in (await client.get(url)).text

        form = {"_token": token, "title": "Changed"}
        await client.post(f"/content-studio/entries/{entry_id}", data=form)
        assert (
            f'data-kc-saved="kc-draft:{user.id}:entry:{entry_id} ' in (await client.get(url)).text
        )


async def test_deleting_asks_first() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, tags="bread")
        async with client.app.scope(), db.session() as session:
            issue = NewsletterIssue(subject="Weekly", body_markdown="Text")
            reader = Subscriber(email="reader@example.com", status="confirmed")
            session.add_all([issue, reader])
            await session.flush()
            tag_id = (await session.scalars(sa.select(ContentTag.id))).one()

        for listing, path, record_id in (
            (f"entries/{entry_id}/edit", "entries", entry_id),
            (f"issues/{issue.id}/edit", "issues", issue.id),
            ("tags", "tags", tag_id),
            ("subscribers", "subscribers", reader.id),
        ):
            url = f"/content-studio/{path}/{record_id}/delete"
            listed = (await client.get(f"/content-studio/{listing}")).text
            assert f'{url}">' in listed and f'action="http://testserver{url}"' not in listed
            asked = await client.get(url)
            asked.assert_ok()
            assert f'{url}"' in asked.text and 'method="post"' in asked.text
            (await client.get(url)).assert_ok()  # still there
            (await client.post(url, data={"_token": token})).assert_redirect()
            (await client.get(url)).assert_not_found()


async def test_a_schedule_at_a_time_the_clocks_skip_is_refused() -> None:
    from dataclasses import replace

    app = replace(
        app_options(),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, timezone="Europe/Vienna")),
    )
    async with Browser(app) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        form = {"_token": token, "title": "Spring", "publish_at": "2027-03-28T02:30"}
        refused = await client.post("/content-studio/entries", data=form)
        refused.assert_unprocessable()
        assert "is not a date and time in Europe/Vienna." in refused.text


async def test_long_lists_come_in_pages_and_say_what_was_done() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            for number in range(60):
                session.add(Subscriber(email=f"reader{number:02}@example.com", status="confirmed"))

        first = (await client.get("/content-studio/subscribers")).assert_ok()
        first.assert_see("60 subscriber(s)")
        first.assert_see("Page 1 of 2")
        first.assert_dont_see("reader00@example.com")
        second = await client.get("/content-studio/subscribers?status=confirmed&page=2")
        second.assert_see("reader00@example.com")
        past = await client.get("/content-studio/subscribers?page=9")
        past.assert_see("Page 2 of 2")
        none = await client.get("/content-studio/subscribers?q=nobody")
        none.assert_see("No subscribers match.")

        added = await client.post(
            "/content-studio/subscribers", data={"_token": token, "email": "new@example.com"}
        )
        assert added.status_code == 303
        (await client.get("/content-studio/subscribers")).assert_see(
            "new@example.com is subscribed."
        )
        for _attempt in range(2):
            await client.post("/content-studio/tags", data={"_token": token, "name": "Food"})
        (await client.get("/content-studio/tags")).assert_see(
            "A tag with the same address already exists: Food"
        )


async def test_saving_an_entry_says_that_it_is_saved() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(
            client, token, collection_slug="articles", title="Kept", publish=False
        )
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_see("Saved.")
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_dont_see("Saved.")


async def test_the_entry_list_keeps_its_filters_across_pages_and_says_what_was_deleted() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            for number in range(60):
                session.add(
                    ContentEntry(
                        collection_slug="articles", title=f"Story {number:02}", slug=f"s-{number}"
                    )
                )

        first = await client.get("/content-studio?collection=articles&status=draft&q=Story")
        first.assert_see('<bdi dir="ltr">/articles/s-')
        first.assert_see("collection=articles&amp;status=draft&amp;q=Story&amp;page=2")
        entry_id = await create_entry_via_studio(
            client, token, collection_slug="articles", title="Gone", publish=False
        )
        await client.post(f"/content-studio/entries/{entry_id}/delete", data={"_token": token})
        (await client.get("/content-studio")).assert_see("Entry deleted.")


async def test_the_studio_links_back_to_the_admin_panel() -> None:
    async def nothing(_request: Request) -> Response:
        return html("")

    def web(router: Router) -> None:
        router.get("/admin", nothing).name("admin.dashboard")  # as karu-admin names it

    options = replace(app_options(), routes=Routes(web=web))
    async with Browser(options) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        (await client.get("/content-studio/")).assert_ok().assert_see('href="/admin">Admin</a>')


async def test_preview_does_not_leak_saved_banner_and_publish_unpublish_flash_status() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(
            client, token, collection_slug="articles", title="Draft Note", publish=False
        )
        # Consume the initial Saved. flash from creation.
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_see("Saved.")

        # Clicking Preview saves and redirects to preview, and must not leak Saved. onto New entry.
        (
            await client.post(
                f"/content-studio/entries/{entry_id}",
                data={
                    "_token": token,
                    "title": "Draft Note",
                    "slug": "draft-note",
                    "body_format": "markdown",
                    "body_markdown": "Body",
                    "action": "preview",
                },
            )
        ).assert_redirect(f"/content-studio/entries/{entry_id}/preview")
        (await client.get(f"/content-studio/entries/{entry_id}/preview")).assert_ok()
        (
            await client.get("/content-studio/entries/new?collection=articles")
        ).assert_ok().assert_dont_see("Saved.")

        # Publish flashes Published., Unpublish flashes Unpublished.
        await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Draft Note",
                "slug": "draft-note",
                "body_format": "markdown",
                "body_markdown": "Body",
                "action": "publish",
            },
        )
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_see("Published.")

        await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Draft Note",
                "slug": "draft-note",
                "body_format": "markdown",
                "body_markdown": "Body",
                "action": "unpublish",
            },
        )
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_see(
            "Unpublished."
        ).assert_dont_see("Saved.")

        # Newsletter issue create flashes Saved., while preview does not leak Saved.
        created = await client.post(
            "/content-studio/issues",
            data={"_token": token, "subject": "Weekly", "body_markdown": "Hi"},
        )
        issue_edit = created.headers["location"]
        (await client.get(issue_edit)).assert_ok().assert_see("Saved.")
        issue_update = issue_edit.removesuffix("/edit")
        previewed = await client.post(
            issue_update,
            data={"_token": token, "subject": "Weekly", "body_markdown": "Hi", "action": "preview"},
        )
        (await client.get(previewed.headers["location"])).assert_ok()
        (await client.get("/content-studio/issues/new")).assert_ok().assert_dont_see("Saved.")
