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
    assert len(mail_fake.queued_messages()) == 1
    confirm_mail = mail_fake.queued_messages()[0]
    assert confirm_mail.to[0].email == "reader@example.com"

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
