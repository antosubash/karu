"""Tests for newsletter signup, double opt-in, one-click unsubscribe, and idempotent delivery."""

from __future__ import annotations

import re

import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    sign_in,
)
from karu import db
from karu.testing import MailFake

from karu_content import (
    NewsletterDelivery,
    NewsletterIssue,
    Subscriber,
    send_newsletter_issue,
)

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


async def test_double_opt_in_anti_enumeration_issue_delivery_and_unsubscribe() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail_fake:
            await _run_newsletter_flow(client, mail_fake)


async def _run_newsletter_flow(client: Browser, mail_fake: MailFake) -> None:
    await create_user(client)
    token = await sign_in(client)

    # Cross-site signup is refused
    bad_origin = await client.post(
        "/newsletter/subscribe",
        headers={"Sec-Fetch-Site": "cross-site"},
        data={"email": "reader@example.com"},
    )
    assert bad_origin.status_code == 403

    # Honeypot silently succeeds without creating a subscriber or sending email
    bot = await client.post(
        "/newsletter/subscribe",
        data={"email": "bot@example.com", "website": "http://spam.invalid"},
    )
    bot.assert_ok()
    assert len(mail_fake.queued()) == 0

    # Invalid email returns 422
    invalid = await client.post("/newsletter/subscribe", data={"email": "not-an-email"})
    assert invalid.status_code == 422

    # Legitimate signup queues a confirmation email
    sub_res = await client.post(
        "/newsletter/subscribe",
        data={"email": "Reader@Example.com", "name": "Grace"},
    )
    sub_res.assert_ok()
    sub_res.assert_see("Check your inbox")
    await client.app.wait_background()
    assert len(mail_fake.queued_messages()) == 1
    confirm_mail = mail_fake.queued_messages()[0]
    assert confirm_mail.to[0].email == "reader@example.com"
    assert "bgcolor=" in (confirm_mail.html or "").split("Confirm subscription</a>")[0]

    match = _URL_RE.search(confirm_mail.text or "")
    assert match is not None
    confirm_url = match.group(0).replace("http://testserver", "")

    # Scanner-safe GET does NOT mutate subscriber status
    get_confirm = await client.get(confirm_url)
    get_confirm.assert_ok()
    get_confirm.assert_see("Confirm subscription")
    async with client.app.scope(), db.session(read_only=True) as session:
        sub = (
            await session.scalars(
                sa.select(Subscriber).where(Subscriber.email == "reader@example.com")
            )
        ).one()
        assert sub.status == "pending"

    # POST confirms subscription
    post_confirm = await client.post(confirm_url)
    post_confirm.assert_ok()
    post_confirm.assert_see("You&#39;re subscribed")
    async with client.app.scope(), db.session(read_only=True) as session:
        sub = (
            await session.scalars(
                sa.select(Subscriber).where(Subscriber.email == "reader@example.com")
            )
        ).one()
        assert sub.status == "confirmed"

    # Anti-enumeration: re-subscribing an already-confirmed email sends NO second email
    dup = await client.post(
        "/newsletter/subscribe",
        data={"email": "reader@example.com"},
    )
    dup.assert_ok()
    dup.assert_see("Check your inbox")
    await client.app.wait_background()
    assert len(mail_fake.queued_messages()) == 1

    # Create a published entry and turn it into a newsletter issue in one click
    entry_id = await create_entry_via_studio(
        client,
        token,
        collection_slug="articles",
        title="Issue One Feature",
        summary="Big update inside.",
        body_markdown="## Highlights\n\nEverything works on one machine.",
        publish=True,
    )
    issue_res = await client.post(
        f"/content-studio/entries/{entry_id}/issue",
        data={"_token": token},
    )
    assert issue_res.status_code == 303
    issue_match = re.search(r"/issues/(\d+)/edit", issue_res.headers["location"])
    assert issue_match is not None
    issue_id = int(issue_match.group(1))

    # Preview & send the issue
    preview = await client.get(f"/content-studio/issues/{issue_id}")
    preview.assert_ok()
    preview.assert_see("Issue One Feature")
    preview.assert_see("1 confirmed subscriber")

    send_res = await client.post(
        f"/content-studio/issues/{issue_id}/send",
        data={"_token": token},
    )
    assert send_res.status_code == 303
    assert len(mail_fake.sent_messages()) == 1
    sent_msg = mail_fake.sent_messages()[0]
    assert sent_msg.subject == "Issue One Feature"
    assert sent_msg.to[0].email == "reader@example.com"
    assert "List-Unsubscribe" in sent_msg.headers
    assert sent_msg.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    # A preview text is for the inbox, so the mail itself doesn't show it.
    preview_at = (sent_msg.html or "").index("display:none")
    assert preview_at < (sent_msg.html or "").index("<h1")

    # Re-running the delivery job is idempotent (no duplicate email sent)
    async with client.app.scope():
        await client.app.queue.dispatch_sync(send_newsletter_issue(issue_id=issue_id))
    assert len(mail_fake.sent_messages()) == 1

    async with client.app.scope(), db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        assert issue is not None and issue.status == "sent" and issue.sent_count == 1
        deliveries = list((await session.scalars(sa.select(NewsletterDelivery))).all())
        assert len(deliveries) == 1 and deliveries[0].status == "sent"

    # Sending a second issue must NOT invalidate Issue #1's unsubscribe link
    issue2_create = await client.post(
        "/content-studio/issues",
        data={"_token": token, "subject": "Issue Two", "body_markdown": "Second edition."},
    )
    assert issue2_create.status_code == 303
    issue2_match = re.search(r"/issues/(\d+)/edit", issue2_create.headers["location"])
    assert issue2_match is not None
    issue2_id = int(issue2_match.group(1))
    send2 = await client.post(
        f"/content-studio/issues/{issue2_id}/send",
        data={"_token": token},
    )
    assert send2.status_code == 303
    assert len(mail_fake.sent_messages()) == 2

    # Extract signed List-Unsubscribe URL from Issue #1 and test scanner-safe GET then POST
    unsub_url = sent_msg.headers["List-Unsubscribe"].strip("<>").replace("http://testserver", "")
    (await client.get(unsub_url)).assert_ok().assert_see("Unsubscribe")
    async with client.app.scope(), db.session(read_only=True) as session:
        sub = (
            await session.scalars(
                sa.select(Subscriber).where(Subscriber.email == "reader@example.com")
            )
        ).one()
        assert sub.status == "confirmed"

    (await client.post(unsub_url)).assert_ok().assert_see("unsubscribed")
    async with client.app.scope(), db.session(read_only=True) as session:
        sub = (
            await session.scalars(
                sa.select(Subscriber).where(Subscriber.email == "reader@example.com")
            )
        ).one()
        assert sub.status == "unsubscribed"

    # Studio CSV export escapes spreadsheet formula triggers
    await client.post(
        "/content-studio/subscribers",
        data={"_token": token, "email": "formula@example.com", "name": "=CMD|' /C calc'!A0"},
    )
    csv_res = await client.get("/content-studio/subscribers?format=csv")
    csv_res.assert_ok()
    assert "reader@example.com" in csv_res.text
    assert "'=CMD|' /C calc'!A0" in csv_res.text
    cli_subs = await client.command().run("content:subscribers")
    assert cli_subs.exit_code == 0
    assert "reader@example.com" in cli_subs.output


async def test_confirm_link_cannot_resubscribe_after_unsubscribe() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail_fake:
            await client.post("/newsletter/subscribe", data={"email": "once@example.com"})
            await client.app.wait_background()
            confirm_mail = mail_fake.queued_messages()[0]
            match = _URL_RE.search(confirm_mail.text or "")
            assert match is not None
            confirm_url = match.group(0).replace("http://testserver", "")

            (await client.post(confirm_url)).assert_ok()
            # The link says what happened, and doesn't ask again.
            (await client.get(confirm_url)).assert_ok().assert_dont_see("Confirm subscription")

            async with client.app.scope(), db.session(read_only=True) as session:
                sub = (
                    await session.scalars(
                        sa.select(Subscriber).where(Subscriber.email == "once@example.com")
                    )
                ).one()
                from karu_content.newsletter import unsubscribe_url

                unsub_url = unsubscribe_url(sub.id, sub.email).replace("http://testserver", "")

            (await client.post(unsub_url)).assert_ok()
            again = (await client.get(unsub_url)).assert_ok()
            again.assert_see("You&#39;ve been unsubscribed")
            again.assert_dont_see("<button")
            cut_off = await client.get(confirm_url[:-3])
            assert cut_off.status_code == 403
            cut_off.assert_see("This link no longer works")

            # Replaying the still-valid 48h confirmation link must be rejected
            replay = await client.post(confirm_url)
            assert replay.status_code == 403
            async with client.app.scope(), db.session(read_only=True) as session:
                sub = (
                    await session.scalars(
                        sa.select(Subscriber).where(Subscriber.email == "once@example.com")
                    )
                ).one()
                assert sub.status == "unsubscribed"


async def test_unsubscribe_link_survives_app_key_rotation(tmp_path: object) -> None:
    import base64
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    db_path = tmp_path / "rotate.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    old_key = "base64:" + base64.b64encode(b"1" * 32).decode()
    new_key = "base64:" + base64.b64encode(b"2" * 32).decode()

    async with Browser(app_options(extra_env={"DB_URL": db_url, "APP_KEY": old_key})) as client1:
        assert (await client1.command().run("migrate")).exit_code == 0
        with MailFake(client1.app.mail) as mail_fake:
            await client1.post("/newsletter/subscribe", data={"email": "rotate@example.com"})
            await client1.app.wait_background()
            match = _URL_RE.search(mail_fake.queued_messages()[0].text or "")
            assert match is not None
            await client1.post(match.group(0).replace("http://testserver", ""))
            async with client1.app.scope(), db.session(read_only=True) as session:
                sub = (
                    await session.scalars(
                        sa.select(Subscriber).where(Subscriber.email == "rotate@example.com")
                    )
                ).one()
                from karu_content.newsletter import unsubscribe_url

                old_unsub_url = unsubscribe_url(sub.id, sub.email).replace("http://testserver", "")

    async with Browser(
        app_options(
            extra_env={
                "DB_URL": db_url,
                "APP_KEY": new_key,
                "APP_PREVIOUS_KEYS": old_key,
            }
        )
    ) as client2:
        (await client2.post(old_unsub_url)).assert_ok().assert_see("unsubscribed")
        async with client2.app.scope(), db.session(read_only=True) as session:
            sub = (
                await session.scalars(
                    sa.select(Subscriber).where(Subscriber.email == "rotate@example.com")
                )
            ).one()
            assert sub.status == "unsubscribed"


async def test_dispatch_issue_rolls_back_when_queue_dispatch_fails(monkeypatch: object) -> None:
    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    async with Browser(app_options()) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            sub = Subscriber(email="qfail@example.com", status="confirmed")
            issue = NewsletterIssue(subject="Rollback Test", body_markdown="Hello", status="draft")
            session.add_all([sub, issue])
            await session.flush()
            issue_id = issue.id

        async def boom(_job: object) -> None:
            raise RuntimeError("queue broker unreachable")

        monkeypatch.setattr(client.app.queue, "dispatch", boom)

        from karu_content.newsletter import dispatch_issue

        async with client.app.scope():
            with pytest.raises(RuntimeError, match="queue broker unreachable"):
                await dispatch_issue(issue_id)

        async with client.app.scope(), db.session(read_only=True) as session:
            refreshed = await session.get(NewsletterIssue, issue_id)
            assert refreshed is not None
            assert refreshed.status == "draft"
            assert refreshed.recipient_count == 0
            deliveries = list((await session.scalars(sa.select(NewsletterDelivery))).all())
            assert deliveries == []


async def test_cancelled_delivery_marks_row_failed_and_propagates(monkeypatch: object) -> None:
    import asyncio

    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    async with Browser(app_options()) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            sub = Subscriber(email="cancel@example.com", status="confirmed")
            issue = NewsletterIssue(
                subject="Cancel Test", body_markdown="Hello", status="sending", recipient_count=1
            )
            session.add_all([sub, issue])
            await session.flush()
            session.add(
                NewsletterDelivery(
                    issue_id=issue.id,
                    subscriber_id=sub.id,
                    email=sub.email,
                    status="queued",
                )
            )
            await session.flush()
            issue_id = issue.id

        class _CancellingPending:
            async def send(self, _mail: object) -> None:
                raise asyncio.CancelledError

        monkeypatch.setattr(client.app.mail, "to", lambda *_a, **_kw: _CancellingPending())

        from karu.queue.contracts import QueueError

        async with client.app.scope():
            with pytest.raises(QueueError) as exc_info:
                await client.app.queue.dispatch_sync(send_newsletter_issue(issue_id=issue_id))
            assert isinstance(exc_info.value.__cause__, asyncio.CancelledError)

        async with client.app.scope(), db.session(read_only=True) as session:
            delivery = (await session.scalars(sa.select(NewsletterDelivery))).one()
            assert delivery.status == "failed"
            assert delivery.error == "Cancelled during delivery."

        # A retry with no remaining queued deliveries still finalizes the issue
        async with client.app.scope():
            await client.app.queue.dispatch_sync(send_newsletter_issue(issue_id=issue_id))

        async with client.app.scope(), db.session(read_only=True) as session:
            refreshed_issue = await session.get(NewsletterIssue, issue_id)
            assert refreshed_issue is not None
            assert refreshed_issue.status == "sent"
            assert refreshed_issue.failed_count == 1
