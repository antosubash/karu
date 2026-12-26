"""What signing up for the newsletter tells the visitor, and how much mail an address gets."""

from __future__ import annotations

import asyncio
import os
import re

import pytest
import sqlalchemy as sa
from content_app import Browser, app_options, sample_collections
from karu import db
from karu.testing import MailFake, postgres_schema

from karu_content import ContentPackage, Subscriber, anyone, newsletter
from karu_content.newsletter import CONFIRM_MAILS_PER_DAY, clean_address, subscribe


async def _sign_up(client: Browser, email: str, name: str = "Grace") -> tuple[int, str]:
    answer = await client.post("/newsletter/subscribe", data={"email": email, "name": name})
    return answer.status_code, answer.text


async def _subscribers(client: Browser) -> list[Subscriber]:
    async with client.app.scope(), db.session(read_only=True) as session:
        return list((await session.scalars(sa.select(Subscriber))).all())


def _confirm_links(mail: MailFake) -> list[str]:
    texts = "\n".join(message.text or "" for message in mail.queued_messages())
    return re.findall(r"http://testserver(\S+/confirm/\S+)", texts)


async def test_the_answer_does_not_depend_on_the_subscriber() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail:
            async with client.app.scope(), db.session() as session:
                session.add(Subscriber(email="known@example.com", status="confirmed"))

            known = await _sign_up(client, "known@example.com", "a\x00b")
            unknown = await _sign_up(client, "unknown@example.com", "a\x00b")
            # Nothing that takes longer for one of them happened before the answer.
            assert mail.queued_messages() == []
            assert len(await _subscribers(client)) == 1
            await client.app.wait_background()

            assert known == unknown
            assert known[0] == 200
            assert [m.to[0].email for m in mail.queued_messages()] == ["unknown@example.com"]
        assert {s.email: s.name for s in await _subscribers(client)}["unknown@example.com"] == "ab"


async def test_an_address_gets_a_few_confirmation_mails_a_day() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail:
            for spelling in ("ann@example.com", "Ann@Example.com", "ann(hello)@example.com") * 2:
                assert (await _sign_up(client, spelling))[0] == 200
                await client.app.wait_background()

            assert len(mail.queued_messages()) == CONFIRM_MAILS_PER_DAY
            assert {str(m.to[0].format()) for m in mail.queued_messages()} == {"ann@example.com"}
            assert [s.email for s in await _subscribers(client)] == ["ann@example.com"]

            # The link of the last mail works, whatever was asked for since.
            (await client.post(_confirm_links(mail)[-1])).assert_ok()
            assert [s.status for s in await _subscribers(client)] == ["confirmed"]


async def test_signups_at_the_same_time_share_the_limit() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail:
            await asyncio.gather(*(_sign_up(client, "ann@example.com") for _ in range(12)))
            await client.app.wait_background()
            links = _confirm_links(mail)
            assert len(links) == CONFIRM_MAILS_PER_DAY
            assert 200 in [(await client.post(link)).status_code for link in links]


async def test_an_address_deleted_by_an_editor_is_not_mailed_more_often() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        with MailFake(client.app.mail) as mail:
            async with client.app.scope():
                for _ in range(CONFIRM_MAILS_PER_DAY + 2):
                    await subscribe("ann@example.com")
                    async with db.session() as session:
                        await session.execute(sa.delete(Subscriber))
            assert len(mail.queued_messages()) == CONFIRM_MAILS_PER_DAY


@pytest.mark.parametrize("email", [f"{'a' * 300}@example.com", f"a@{'b' * 300}.com", "a\x00@b.co"])
async def test_an_address_that_cannot_be_stored_is_refused(email: str) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        assert (await _sign_up(client, email))[0] == 422


def test_an_address_is_stored_without_comments() -> None:
    assert clean_address(" Ann(work)@Example.com ") == "ann@example.com"


async def test_signups_are_counted_by_network() -> None:
    package = ContentPackage(can_edit=anyone, collections=sample_collections())
    async with Browser(app_options(package)) as client, client.refresh_database():
        statuses = [(await _sign_up(client, "not-an-address"))[0] for _ in range(11)]
        assert statuses == [422] * 10 + [429]
    assert package.subscribe_throttle is not None


@pytest.mark.skipif("KARU_TEST_POSTGRES_URL" not in os.environ, reason="needs PostgreSQL")
async def test_two_signups_at_once_confirm_once(monkeypatch: pytest.MonkeyPatch) -> None:
    package = ContentPackage(
        can_edit=anyone, collections=sample_collections(), require_double_opt_in=False
    )
    events: list[object] = []
    both_read, find = asyncio.Barrier(2), newsletter._find_or_add_subscriber

    async def find_together(email: str, name: str) -> Subscriber:
        found = await find(email, name)
        await both_read.wait()
        return found

    async def emit(event: object) -> None:
        events.append(event)

    monkeypatch.setattr(newsletter, "_find_or_add_subscriber", find_together)
    monkeypatch.setattr(newsletter, "emit", emit)
    async with (
        postgres_schema() as url,
        Browser(app_options(package, extra_env={"DB_URL": url})) as client,
    ):
        (await client.command().run("migrate")).assert_success()

        async def sign_up() -> str:
            async with client.app.scope():
                return (await subscribe("ann@example.com")).status

        assert await asyncio.gather(sign_up(), sign_up()) == ["confirmed"] * 2
    assert len(events) == 1
