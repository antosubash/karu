"""Unit, validation, public form, newsletter, and CLI edge-case tests for ``karu-content``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
import sqlalchemy as sa
from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in
from karu import App, dates, db
from karu.testing import TestClient

from karu_content import (
    Collection,
    ContentEntry,
    ContentPackage,
    Field,
    NewsletterIssue,
    Subscriber,
    SubscriberConfirmed,
    anyone,
    confirm_subscriber,
    create_issue_from_entry,
    estimate_reading_minutes,
    render_markdown,
    strip_markdown,
    unsubscribe_subscriber,
)
from karu_content.collections import validate_custom_fields


def test_markdown_blocks_lists_quotes_hr_and_helpers() -> None:
    assert str(render_markdown("")) == ""
    assert str(render_markdown("   \n  ")) == ""
    assert strip_markdown("") == ""
    assert estimate_reading_minutes("") == 1
    assert estimate_reading_minutes("word " * 450) == 3

    md = "\n".join(
        [
            "```",
            "plain <script>code</script>",
            "```",
            "",
            "---",
            "",
            "- Alpha **one**",
            "* Beta `two`",
            "",
            "1. First",
            "2. Second",
            "",
            "> Quoted line one",
            "> Quoted line two",
        ]
    )
    html = str(render_markdown(md))
    assert "<pre><code>plain &lt;script&gt;code&lt;/script&gt;\n</code></pre>" in html
    assert "<hr>" in html
    assert "<li>Alpha <strong>one</strong></li>" in html
    assert "<li>Beta <code>two</code></li>" in html
    assert "<ol>\n<li>First</li>\n<li>Second</li>\n</ol>" in html
    assert "<blockquote>\n<p>Quoted line one\nQuoted line two</p>\n</blockquote>" in html

    plain = strip_markdown("## Title\n\n> Quote\n\n```py\nx = 1\n```")
    assert "Title" in plain
    assert "Quote" in plain
    assert "```" not in plain


def test_collection_field_validation_and_package_config_errors() -> None:
    col = Collection(
        slug="items",
        label="Items",
        fields=(
            Field("featured", "Featured", kind="checkbox"),
            Field("title_tag", "Title Tag", kind="text", required=True),
            Field("weight", "Weight", kind="number"),
            Field("tier", "Tier", kind="select", options=(("free", "Free"), ("pro", "Pro"))),
        ),
    )
    cleaned, errors = validate_custom_fields(
        col,
        {"featured": True, "title_tag": "", "weight": "not-a-num", "tier": "free"},
    )
    assert cleaned["featured"] is True
    assert "field_title_tag" in errors
    assert "field_weight" in errors

    cleaned2, errors2 = validate_custom_fields(
        col,
        {"featured": "on", "title_tag": "Hello", "weight": "2.5", "tier": "pro"},
    )
    assert not errors2
    assert cleaned2 == {"featured": True, "title_tag": "Hello", "weight": 2.5, "tier": "pro"}

    cleaned3, _ = validate_custom_fields(col, {"featured": "0", "title_tag": "Ok"})
    assert cleaned3["featured"] is False

    # Collection and Field definition validation collects all problems
    bad_col = Collection(
        slug="BAD SLUG",
        label="Bad",
        path="/",
        default_format=cast(Any, "html"),
        per_page=200,
        fields=(
            Field("dup", "Dup 1", kind=cast(Any, "bogus")),
            Field("dup", "Dup 2", kind="select", options=()),
        ),
    )
    problems: list[Exception] = []
    bad_col.validate_definition(problems)
    assert len(problems) >= 6

    # ContentPackage startup collects all package-level configuration problems
    bad_pkg = ContentPackage(
        collections=(),
        feed_limit=0,
        cache_ttl=-1,
        max_snapshots_per_entry=-5,
        default_locale="not a valid locale!!!",
        editor_path="/same",
        newsletter_path="/same",
    )
    with pytest.raises(ExceptionGroup) as exc_info:
        App(app_options(bad_pkg))
    messages = " ".join(str(e) for e in exc_info.value.exceptions)
    assert "at least one Collection" in messages
    assert "feed_limit" in messages
    assert "cache_ttl" in messages
    assert "max_snapshots_per_entry" in messages
    assert "default_locale" in messages
    assert "collides" in messages


async def test_newsletter_direct_opt_in_visual_issue_extraction_and_token_edge_cases() -> None:
    pkg = ContentPackage(
        can_edit=anyone,
        require_double_opt_in=False,
        subscribe_throttle=None,
        from_email="news@example.com",
        from_name="Karu News",
    )
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        confirmed_events: list[SubscriberConfirmed] = []
        client.app.events.listen(SubscriberConfirmed, confirmed_events.append)

        # Direct opt-in (require_double_opt_in=False) confirms immediately without confirmation mail
        resp = await client.post(
            "/newsletter/subscribe",
            headers={"origin": "http://testserver"},
            data={"email": "direct@example.com", "name": "Direct Reader"},
        )
        resp.assert_ok()
        assert "subscribed" in resp.text.lower()
        await client.app.wait_background()
        assert len(confirmed_events) == 1
        assert confirmed_events[0].email == "direct@example.com"

        # confirm_subscriber / unsubscribe_subscriber with empty or invalid tokens return None
        async with client.app.scope():
            assert await confirm_subscriber(999999, "") is None
            assert await unsubscribe_subscriber(999999, "") is None
            assert await unsubscribe_subscriber(999999, "bad-token") is None

        async with client.app.scope(), db.session(read_only=True) as session:
            saved_sub = (
                await session.scalars(
                    sa.select(Subscriber).where(Subscriber.email == "direct@example.com")
                )
            ).one()
            sub_id = saved_sub.id

        async with client.app.scope():
            assert await unsubscribe_subscriber(sub_id, "wrong-token") is None

        # create_issue_from_entry extracts text from visual Page Builder blocks & nested slots
        async with client.app.scope(), db.session() as session:
            visual_entry = ContentEntry(
                collection_slug="articles",
                title="Visual Story",
                slug="visual-story",
                summary="Lead summary",
                body_format="blocks",
                blocks=[
                    {
                        "id": "b1",
                        "type": "hero",
                        "props": {"heading": "Big Hero", "subtitle": "Sub line"},
                        "slots": {
                            "children": [
                                {
                                    "id": "b2",
                                    "type": "richtext",
                                    "props": {"body": "Nested slot paragraph"},
                                    "slots": {},
                                }
                            ]
                        },
                    }
                ],
                status="published",
                published_at=dates.now(),
            )
            session.add(visual_entry)
            await session.flush()
            await session.refresh(visual_entry)

        async with client.app.scope():
            issue = await create_issue_from_entry(visual_entry, author_id="1")
            assert "Big Hero" in issue.body_markdown
            assert "Nested slot paragraph" in issue.body_markdown
            assert "http://testserver/articles/visual-story" in issue.body_markdown


async def test_public_forms_error_paths_and_locale_fallback() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Markdown Only",
            slug="md-only",
            body_format="markdown",
            publish=True,
        )

        # Missing entry -> 404
        missing = await client.post(
            "/articles/_forms/f1/does-not-exist",
            headers={"origin": "http://testserver"},
            data={"email": "a@example.com"},
        )
        assert missing.status_code == 404

        # Non-visual entry -> 404
        non_visual = await client.post(
            "/articles/_forms/f1/md-only",
            headers={"origin": "http://testserver"},
            data={"email": "a@example.com"},
        )
        assert non_visual.status_code == 404

        # Visual entry in non-default locale (es) falls back when locale not specified
        async with client.app.scope(), db.session() as session:
            es_entry = ContentEntry(
                collection_slug="articles",
                title="Contacto",
                slug="contacto",
                locale="es",
                body_format="blocks",
                blocks=[
                    {
                        "id": "form-es",
                        "type": "form",
                        "props": {
                            "heading": "Contacto",
                            "fields": [{"name": "email", "label": "Email", "kind": "email"}],
                        },
                        "slots": {},
                    }
                ],
                status="published",
                published_at=dates.now(),
            )
            session.add(es_entry)

        # Missing form_id -> 404
        bad_form = await client.post(
            "/articles/_forms/missing-form/contacto",
            headers={"origin": "http://testserver"},
            data={"email": "hola@example.com"},
        )
        assert bad_form.status_code == 404

        # Valid submission without ?locale= falls back to es entry and redirects with ?locale=es
        ok_form = await client.post(
            "/articles/_forms/form-es/contacto",
            headers={"origin": "http://testserver"},
            data={"email": "hola@example.com"},
        )
        assert ok_form.status_code == 303
        assert "locale=es" in ok_form.headers["location"]


async def test_cli_commands_empty_error_and_success_paths() -> None:
    async with TestClient(app_options()) as client, client.refresh_database():
        # Empty-state commands
        entries_empty = await client.command().run("content:entries")
        assert entries_empty.exit_code == 0
        assert "No content entries" in entries_empty.output

        subs_empty = await client.command().run("content:subscribers")
        assert subs_empty.exit_code == 0
        assert "No newsletter subscribers" in subs_empty.output

        snaps_empty = await client.command().run("content:snapshots")
        assert snaps_empty.exit_code == 0
        assert "No snapshots found" in snaps_empty.output

        snap_all_empty = await client.command().run("content:snapshot")
        assert snap_all_empty.exit_code == 0
        assert "No entries to snapshot" in snap_all_empty.output

        sched_empty = await client.command().run("content:schedule-run")
        assert sched_empty.exit_code == 0
        assert "No scheduled entries due" in sched_empty.output

        # Error paths
        sync_no_dir = await client.command().run("content:sync")
        assert sync_no_dir.exit_code != 0

        pub_missing = await client.command().run("content:publish", "articles", "nope")
        assert pub_missing.exit_code != 0

        snap_bad_target = await client.command().run("content:snapshot", "no-slash")
        assert snap_bad_target.exit_code != 0

        snap_missing = await client.command().run("content:snapshot", "articles/nope")
        assert snap_missing.exit_code != 0

        rollback_missing = await client.command().run("content:rollback", "999999")
        assert rollback_missing.exit_code != 0

        send_missing = await client.command().run("content:send-issue", "999999")
        assert send_missing.exit_code != 0

        # Seed a due scheduled entry, a confirmed subscriber, and a draft issue
        async with client.app.scope(), db.session() as session:
            due = ContentEntry(
                collection_slug="articles",
                title="Due Entry",
                slug="due-entry",
                status="draft",
                publish_at=dates.now() - timedelta(minutes=5),
            )
            sub = Subscriber(email="cli@example.com", name="CLI Reader", status="confirmed")
            issue = NewsletterIssue(subject="CLI Issue", body_markdown="Hi!", status="draft")
            session.add_all([due, sub, issue])
            await session.flush()
            issue_id = issue.id

        # content:schedule-run publishes due entry
        sched_run = await client.command().run("content:schedule-run")
        assert sched_run.exit_code == 0
        assert "articles/due-entry" in sched_run.output

        # content:send-issue dispatches draft issue
        sent = await client.command().run("content:send-issue", str(issue_id))
        assert sent.exit_code == 0
        assert "1 confirmed subscriber" in sent.output

        # content:snapshot (all) + content:rollback <batch_id>
        batch_cmd = await client.command().run("content:snapshot", "--note", "cli batch")
        assert batch_cmd.exit_code == 0
        batch_id = batch_cmd.output.strip().split()[-1].rstrip(".")
        rb_batch = await client.command().run("content:rollback", batch_id)
        assert rb_batch.exit_code == 0
        assert "Rolled back 1 entry" in rb_batch.output


async def test_form_block_select_field_and_fallback_validation_parity() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        now = dates.now()
        async with client.app.scope(), db.session() as session:
            # 1. Valid form with a 'select' dropdown field
            session.add(
                ContentEntry(
                    collection_slug="articles",
                    title="Pitch Form",
                    slug="pitch-form",
                    body_format="blocks",
                    blocks=[
                        {
                            "id": "pitch-f",
                            "type": "form",
                            "props": {
                                "heading": "Pitch Us",
                                "fields": [
                                    {
                                        "name": "topic",
                                        "label": "Topic",
                                        "kind": "select",
                                        "options": "Architecture, Performance",
                                        "required": True,
                                    }
                                ],
                            },
                            "slots": {},
                        }
                    ],
                    status="published",
                    published_at=now,
                )
            )
            # 2. Unsupported field kind falls back to defaults on both render and submit
            session.add(
                ContentEntry(
                    collection_slug="articles",
                    title="Fallback Form",
                    slug="fallback-form",
                    body_format="blocks",
                    blocks=[
                        {
                            "id": "fb-f",
                            "type": "form",
                            "props": {
                                "heading": "Fallback",
                                "fields": [
                                    {
                                        "name": "weird",
                                        "label": "Weird",
                                        "kind": "unsupported-kind",
                                        "required": True,
                                    }
                                ],
                            },
                            "slots": {},
                        }
                    ],
                    status="published",
                    published_at=now,
                )
            )

        # Render includes <select> with options
        page = await client.get("/articles/pitch-form")
        page.assert_ok()
        assert "<select" in page.text
        assert "Architecture" in page.text

        # Invalid dropdown choice -> 422 with visible error
        bad = await client.post(
            "/articles/_forms/pitch-f/pitch-form",
            headers={"origin": "http://testserver"},
            data={"topic": "NotInList"},
        )
        assert bad.status_code == 422
        assert "invalid choice" in bad.text

        # Valid dropdown choice -> 303 redirect to #kp-sent-pitch-f
        ok = await client.post(
            "/articles/_forms/pitch-f/pitch-form",
            headers={"origin": "http://testserver"},
            data={"topic": "Performance"},
        )
        assert ok.status_code == 303
        assert "#kp-sent-pitch-f" in ok.headers["location"]

        # Fallback form accepts the rendered default fields (name, email, message) cleanly
        fb_ok = await client.post(
            "/articles/_forms/fb-f/fallback-form",
            headers={"origin": "http://testserver"},
            data={"name": "Ada", "email": "ada@example.com", "message": "Hello"},
        )
        assert fb_ok.status_code == 303
        assert "#kp-sent-fb-f" in fb_ok.headers["location"]


async def test_qa_regressions_nul_stripping_csv_whitespace_and_sync_duplicate_slugs(
    tmp_path: Any,
) -> None:
    from karu_content import ContentTag, sync_markdown_dir
    from karu_content.models import ContentSnapshot

    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # 1. NUL bytes stripped across Studio entries, tags, issues, snapshots, and search
        eid = await create_entry_via_studio(
            client,
            token,
            title="Clean\x00Title",
            slug="clean-slug",
            summary="Sum\x00mary",
            body_markdown="Body\x00Text",
            tags="tag\x00one",
        )
        await client.post(
            "/content-studio/tags",
            data={"_token": token, "name": "Tag\x00Two", "description": "Desc\x00"},
        )
        await client.post(
            "/content-studio/issues",
            data={
                "_token": token,
                "subject": "Sub\x00ject",
                "preview_text": "Pre\x00view",
                "body_markdown": "Mail\x00Body",
            },
        )
        await client.post(
            f"/content-studio/entries/{eid}/snapshots",
            data={"_token": token, "note": "Snap\x00Note"},
        )
        assert (await client.get("/content-studio?q=Clean%00Title")).status_code == 400
        assert (await client.get("/content-studio/subscribers?q=foo%00bar")).status_code == 400

        async with client.app.scope(), db.session(read_only=True) as session:
            entry = await session.get(ContentEntry, eid)
            assert entry is not None
            assert "\x00" not in entry.title
            assert "\x00" not in entry.summary
            assert "\x00" not in entry.body_markdown
            tags = list((await session.scalars(sa.select(ContentTag))).all())
            assert all("\x00" not in t.name and "\x00" not in t.description for t in tags)
            issues = list((await session.scalars(sa.select(NewsletterIssue))).all())
            assert all("\x00" not in i.subject and "\x00" not in i.body_markdown for i in issues)
            snaps = list((await session.scalars(sa.select(ContentSnapshot))).all())
            assert all("\x00" not in s.note for s in snaps)

        # 2. Malformed publish_at and invalid/oversized cover_image -> 422 with inline error
        bad_entry = await client.post(
            "/content-studio/entries",
            data={
                "_token": token,
                "collection_slug": "articles",
                "title": "Bad Meta",
                "publish_at": "not-a-date",
                "cover_image": "https://example.com/" + "a" * 520,
            },
        )
        assert bad_entry.status_code == 422
        assert "kc-error" in bad_entry.text

        # 3. CSV formula injection escaping with leading space and leading newline
        async with client.app.scope(), db.session() as session:
            session.add_all(
                [
                    Subscriber(email="space@example.com", name=" =1+1", status="confirmed"),
                    Subscriber(email="nl@example.com", name="\n=1+1", status="confirmed"),
                ]
            )
        csv_resp = await client.get("/content-studio/subscribers?format=csv")
        csv_resp.assert_ok()
        assert "' =1+1" in csv_resp.text
        assert "'\n=1+1" in csv_resp.text

        # 4. Markdown sync duplicate slugs across two .md files report collision, no overwrite
        articles_dir = tmp_path / "articles"
        articles_dir.mkdir()
        (articles_dir / "dup1.md").write_text("---\ntitle: Dup One\nslug: dup-slug\n---\nOne\n")
        (articles_dir / "dup2.md").write_text("---\ntitle: Dup Two\nslug: dup-slug\n---\nTwo\n")
        async with client.app.scope():
            report = await sync_markdown_dir(tmp_path)
        assert report.created == 1
        assert report.updated == 0
        assert any("collides with another synced file" in err for err in report.errors)
