"""What the studio does before a newsletter issue goes out."""

from __future__ import annotations

import pytest
from content_app import Browser, app_options, create_user, sign_in
from karu import db
from karu.testing import MailFake

from karu_content import Collection, NewsletterIssue, Subscriber
from karu_content.handlers import issue_trials


async def test_send_asks_first_and_a_test_goes_to_the_editor_alone() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            session.add(Subscriber(email="reader@example.com", status="confirmed"))
            issue = NewsletterIssue(subject="June", body_markdown="Hello")
            session.add(issue)
            await session.flush()
            issue_id = issue.id
        address = f"/content-studio/issues/{issue_id}"

        with MailFake(client.app.mail) as mail:
            (await client.get(f"{address}/send")).assert_ok().assert_see("1 confirmed")
            tried = await client.post(f"{address}/test", data={"_token": token})
            tried.assert_redirect(address)
            (await client.get(address)).assert_see("A test was sent to editor@example.com.")
            mail.assert_sent(to="editor@example.com")
            assert len(mail.sent()) == 1
        async with client.app.scope(), db.session() as session:
            stored = await session.get_one(NewsletterIssue, issue_id)
            assert (stored.status, stored.recipient_count) == ("draft", 0)


async def test_a_test_that_fails_is_shown_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_args: object) -> None:
        raise OSError("no mail server")

    monkeypatch.setattr(issue_trials, "send_test_issue", fail)
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            issue = NewsletterIssue(subject="June", body_markdown="Hello")
            session.add(issue)
            await session.flush()
            issue_id = issue.id
        address = f"/content-studio/issues/{issue_id}"

        await client.post(f"{address}/test", data={"_token": token})
        page = (await client.get(address)).assert_ok()
        page.assert_see('class="kc-alert kc-alert-error" role="alert"')
        page.assert_see("The test could not be sent.")


async def test_an_issue_without_readers_cannot_be_sent_from_the_page() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        async with client.app.scope(), db.session() as session:
            issue = NewsletterIssue(subject="June", body_markdown="Hello")
            session.add(issue)
            await session.flush()
            issue_id = issue.id

        page = (await client.get(f"/content-studio/issues/{issue_id}/send")).assert_ok()
        page.assert_see("nobody to send to")
        assert "Send now" not in page.text


def test_a_label_is_never_cut() -> None:
    assert Collection(slug="news", label="News").singular_label == "News entry"
    assert Collection(slug="news", label="News", singular="Story").singular_label == "Story"
