"""How the jobs of a newsletter issue share its deliveries, and what they do after a failure."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from content_app import Browser, app_options
from karu import db
from karu.brand import Brand
from karu.queue import Worker, queue_migration
from karu.testing import MailFake, postgres_schema

from karu_content import (
    ContentPackage,
    NewsletterDelivery,
    NewsletterIssue,
    NewsletterSent,
    Subscriber,
    anyone,
    dispatch_issue,
    newsletter,
    send_newsletter_issue,
)

_NEEDS_POSTGRES = pytest.mark.skipif(
    "KARU_TEST_POSTGRES_URL" not in os.environ, reason="needs PostgreSQL"
)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=_NEEDS_POSTGRES)])
async def client(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[Browser]:
    """An app on the ``database`` queue, whose jobs wait for a worker."""
    if request.param == "sqlite":
        async with _queued_app(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}") as browser:
            yield browser
    else:
        async with postgres_schema() as url, _queued_app(url) as browser:
            yield browser


@asynccontextmanager
async def _queued_app(url: str) -> AsyncGenerator[Browser]:
    options = app_options(extra_env={"DB_URL": url, "QUEUE_DRIVER": "database"})
    options = replace(options, migrations=(*options.migrations, queue_migration()))
    async with Browser(options) as browser:
        (await browser.command().run("migrate")).assert_success()
        yield browser


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    async def emit(event: object) -> None:
        seen.append(event)

    monkeypatch.setattr(newsletter, "emit", emit)
    return seen


async def _add_issue(client: Browser, subscribers: int) -> int:
    async with client.app.scope(), db.session() as session:
        session.add_all(
            Subscriber(email=f"reader{n}@example.com", status="confirmed")
            for n in range(subscribers)
        )
        issue = NewsletterIssue(subject="News", body_markdown="Text")
        session.add(issue)
        await session.flush()
        return issue.id


async def _dispatch(client: Browser, issue_id: int) -> None:
    async with client.app.scope():
        await dispatch_issue(issue_id)


async def _work(client: Browser, *, concurrency: int = 1, max_jobs: int | None = None) -> int:
    """Run the jobs that are due, and return how many ran."""
    worker = Worker(
        client.app.queue, stop_when_empty=True, concurrency=concurrency, max_jobs=max_jobs
    )
    return await worker.run()


async def _issue(client: Browser, issue_id: int) -> NewsletterIssue:
    async with client.app.scope(), db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        assert issue is not None
        return issue


async def _statuses(client: Browser) -> list[str]:
    async with client.app.scope(), db.session(read_only=True) as session:
        rows = await session.scalars(
            sa.select(NewsletterDelivery.status).order_by(NewsletterDelivery.id)
        )
        return list(rows.all())


def _recipients(mails: MailFake) -> list[str]:
    return sorted(message.to[0].email for message in mails.sent_messages())


async def test_an_issue_is_sent_by_as_many_jobs_as_it_takes(
    client: Browser, events: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(newsletter, "_RUN_SECONDS", 0.0)  # one mail a job
    issue_id = await _add_issue(client, 7)
    with MailFake(client.app.mail) as mails:
        await _dispatch(client, issue_id)
        assert await _work(client, max_jobs=2) == 2
        halfway = await _issue(client, issue_id)
        assert (halfway.status, halfway.sent_count) == ("sending", 2)
        assert await _work(client) == 5
        assert _recipients(mails) == [f"reader{n}@example.com" for n in range(7)]
    issue = await _issue(client, issue_id)
    assert (issue.status, issue.sent_count, issue.failed_count) == ("sent", 7, 0)
    assert events == [
        NewsletterSent(issue_id=issue_id, subject="News", sent_count=7, failed_count=0)
    ]


async def test_the_timeout_of_the_app_does_not_cut_an_issue_short(client: Browser) -> None:
    issue_id = await _add_issue(client, 1)
    client.app.queue.default_timeout = 0.001
    with MailFake(client.app.mail):
        await _dispatch(client, issue_id)
        await _work(client)
    assert (await _issue(client, issue_id)).sent_count == 1


async def test_duplicated_jobs_send_no_mail_twice(
    client: Browser, events: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(newsletter, "_RUN_SECONDS", 0.0)
    issue_id = await _add_issue(client, 9)
    with MailFake(client.app.mail) as mails:
        await _dispatch(client, issue_id)
        async with client.app.scope():
            for _ in range(3):
                await client.app.queue.dispatch(send_newsletter_issue(issue_id=issue_id))
        await _work(client, concurrency=4)
        client.travel(timedelta(minutes=6))  # a job that saw the last mails under way looks again
        await _work(client, concurrency=4)
        assert _recipients(mails) == [f"reader{n}@example.com" for n in range(9)]
    issue = await _issue(client, issue_id)
    assert (issue.status, issue.sent_count) == ("sent", 9)
    assert len(events) == 1


async def test_a_mail_server_that_hangs_fails_its_mails_and_not_the_issue(
    client: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(newsletter, "_RUN_SECONDS", 0.0)
    monkeypatch.setattr(newsletter, "_MAIL_SECONDS", 0.01)

    class _Hanging:
        async def send(self, _mail: object) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(client.app.mail, "to", lambda *_a, **_kw: _Hanging())
    issue_id = await _add_issue(client, 6)  # more than the job has tries
    await _dispatch(client, issue_id)
    await _work(client)
    assert await _statuses(client) == ["failed"] * 6
    issue = await _issue(client, issue_id)
    assert (issue.status, issue.failed_count) == ("sent", 6)


async def test_a_delivery_of_a_killed_worker_does_not_keep_the_issue_open(
    client: Browser,
) -> None:
    issue_id = await _add_issue(client, 2)
    with MailFake(client.app.mail) as mails:
        await _dispatch(client, issue_id)
        async with client.app.scope(), db.session() as session:
            first = sa.select(sa.func.min(NewsletterDelivery.id)).scalar_subquery()
            await session.execute(
                sa.update(NewsletterDelivery)
                .where(NewsletterDelivery.id == first)
                .values(status="sending")
            )
        assert await _work(client) == 1  # the next job waits
        assert (await _issue(client, issue_id)).status == "sending"
        client.travel(timedelta(minutes=6))
        assert await _work(client) == 1
        assert _recipients(mails) == ["reader1@example.com"]
    assert await _statuses(client) == ["failed", "sent"]
    issue = await _issue(client, issue_id)
    assert (issue.status, issue.sent_count, issue.failed_count) == ("sent", 1, 1)


async def test_the_sync_queue_sends_an_issue_in_one_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(newsletter, "_RUN_SECONDS", 0.0)
    async with Browser(app_options()) as client, client.refresh_database():
        issue_id = await _add_issue(client, 150)  # more than are read at once
        with MailFake(client.app.mail) as mails:
            await _dispatch(client, issue_id)
            assert len(set(_recipients(mails))) == len(mails.sent_messages()) == 150
        issue = await _issue(client, issue_id)
        assert (issue.status, issue.sent_count) == ("sent", 150)


async def test_a_job_finds_the_issue_that_a_replica_does_not_have_yet(tmp_path: Path) -> None:
    primary, replica = tmp_path / "primary.db", tmp_path / "replica.db"
    env = {
        "DB_URL": f"sqlite+aiosqlite:///{primary}",
        "DB_READ_URLS": f"sqlite+aiosqlite:///{replica}",
        "QUEUE_DRIVER": "database",
    }
    options = app_options(extra_env=env)
    options = replace(options, migrations=(*options.migrations, queue_migration()))
    async with Browser(options) as client:
        (await client.command().run("migrate")).assert_success()
        # The replica keeps the empty tables, as one that lags behind would.
        source, target = sqlite3.connect(primary), sqlite3.connect(replica)
        with source, target:
            source.backup(target)
        source.close()
        target.close()
        with MailFake(client.app.mail) as mails:
            await _dispatch(client, await _add_issue(client, subscribers=2))
            await _work(client)

        assert len(mails.sent_messages()) == 2


async def test_an_issue_is_mailed_in_the_sites_brand_and_language(tmp_path: Path) -> None:
    # The app speaks English, and the content of this site is in Spanish.
    # A package brand without a name of its own, which the app's name fills in.
    package = ContentPackage(
        default_locale="es", can_edit=anyone, subscribe_throttle=None, brand=Brand()
    )
    options = app_options(package, extra_env={"DB_URL": f"sqlite+aiosqlite:///{tmp_path}/es.db"})
    catalog = tmp_path / "lang" / "es" / "LC_MESSAGES" / "messages.po"  # the app has Spanish
    catalog.parent.mkdir(parents=True)
    catalog.write_text('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n')
    options = replace(
        options,
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="Karu Test")),
        locales_path=str(tmp_path / "lang"),
    )
    async with Browser(options) as client, client.refresh_database():
        await _check_mail(client)


async def _check_mail(client: Browser) -> None:
    issue_id = await _add_issue(client, 1)
    with MailFake(client.app.mail) as mails:
        await _dispatch(client, issue_id)
        (message,) = mails.sent_messages()
    html = message.html or ""
    assert '<html lang="es" dir="ltr">' in html
    assert ">Karu Test</p>" in html  # the name of the brand, over the card
    assert "Text" in html and "/unsubscribe/" in html and "Cancelar suscripción" in html
