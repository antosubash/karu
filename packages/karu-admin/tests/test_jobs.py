"""The failed jobs, and what an admin can do about them."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from admin_app import Browser, app_options, signed_in
from karu.queue import JobEnvelope, MemoryDriver, job
from pydantic import TypeAdapter, ValidationError

from karu_admin import AdminPackage, anyone

PAGE = "/admin/jobs"


@job(name="send_invoice", tries=1)
async def send_invoice(number: int, api_token: str = "") -> None:
    raise ValueError(f"no invoice {number}")


@asynccontextmanager
async def _open(
    can_operate: Any = anyone, driver: str = "memory", **options_: Any
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = app_options(panel, DB_URL="sqlite+aiosqlite:///:memory:", QUEUE_DRIVER=driver)
    options = dataclasses.replace(options, jobs=(send_invoice,), **options_)
    async with signed_in(options) as client:
        yield client


def _driver(client: Browser) -> MemoryDriver:
    return client.app.queue.use("memory")


async def _fail(
    client: Browser,
    name: str = "send_invoice",
    error: Exception | None = None,
    **arguments: Any,
) -> str:
    """Let a job fail for good, and return the address of its page."""
    driver = _driver(client)
    await driver.push(JobEnvelope(id="", job_name=name, payload=arguments))
    taken = await driver.pop(("default",))
    assert taken is not None
    error = error or ValueError("no invoice 7, password=hunter2, national_id=12345")
    return f"{PAGE}/memory/{await driver.fail(*taken, error, connection='memory')}"


async def test_a_failed_job_is_listed_and_shown_without_secrets() -> None:
    async with _open(log_secret_keys=("national_id",)) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_see_text("0 failed jobs")
        address = await _fail(client, number=7, api_token="t0ps3cret", national_id="12345")
        page = (await client.get(PAGE)).assert_ok().assert_see(f'href="{address}"')
        page.assert_see_text("1 failed job").assert_see("send_invoice").assert_see("no invoice 7")
        page.assert_dont_see("hunter2").assert_dont_see("12345").assert_see(
            'aria-current="page">Jobs'
        )
        page = (await client.get(address)).assert_ok().assert_see("no invoice 7")
        page.assert_see("&#34;number&#34;: 7")
        page.assert_see_text_in_order(["Error", "ValueError: no invoice 7", "Traceback"])
        for secret in ("hunter2", "12345", "t0ps3cret"):
            page.assert_dont_see(secret)


async def test_a_queued_mail_keeps_its_links_to_itself() -> None:
    async with _open() as client:
        mail = {"text": "Open /reset-password/t0ps3cret"}
        with pytest.raises(ValidationError, match="t0ps3cret") as quoted:
            TypeAdapter(int).validate_python(mail)
        address = await _fail(client, "karu.mail.send", quoted.value, **mail)
        page = (await client.get(address)).assert_ok().assert_see_text("Not shown, because")
        page.assert_dont_see("t0ps3cret").assert_see("Run it again").assert_see("int_type")
        (await client.get(PAGE)).assert_dont_see("t0ps3cret")


async def test_an_unreadable_job_can_only_be_deleted() -> None:
    async with _open() as client:
        address = await _fail(client)
        _driver(client)._failed[address.rsplit("/", 1)[1]]["payload"] = "{"
        (await client.get(PAGE)).assert_see_text("Unreadable job")
        (await client.get(address)).assert_ok().assert_dont_see("Run it again")
        (await client.post(f"{address}/retry")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("The job can't run again")


async def test_connections_that_share_a_store_are_read_once() -> None:
    async with _open() as client:
        client.app.queue.register_driver("slow", _driver(client))
        await _fail(client)
        (await client.get(PAGE)).assert_see_text("1 failed job")


async def test_a_failed_job_runs_again() -> None:
    async with _open() as client:
        address = await _fail(client)
        done = (await client.post(f"{address}/retry")).assert_redirect(PAGE)
        page = await client.get(done.headers["location"])
        page.assert_see_text("The job is back on its queue").assert_see_text("0 failed jobs")
        assert await client.app.queue.pending_count(connection="memory") == 1
        (await client.post(f"{address}/retry")).assert_not_found()


async def test_a_job_that_cannot_run_again_says_why() -> None:
    async with _open() as client:
        address = await _fail(client)
        record = await _driver(client).find_failed(address.rsplit("/", 1)[1])
        assert record is not None
        _driver(client)._failed[record["uuid"]] = record | {"connection": "gone"}
        (await client.post(f"{address}/retry")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("The job can't run again").assert_see("gone")


async def test_a_failed_job_is_deleted() -> None:
    async with _open() as client:
        address = await _fail(client)
        (await client.post(f"{address}/delete")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("The failed job is deleted")
        for gone in (address, f"{PAGE}/nope/x", f"{PAGE}/sync/x"):
            (await client.get(gone)).assert_not_found()


async def test_only_the_newest_are_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karu_admin.handlers.jobs._LIST_LENGTH", 2)
    async with _open() as client:
        first, *others = [await _fail(client) for _number in range(3)]
        page = await client.get(PAGE)
        page.assert_see_text("3 failed jobs · the newest 2 are shown").assert_dont_see(first)
        for address in others:
            page.assert_see(address)


async def test_nobody_sees_them_until_the_app_says_so() -> None:
    async with _open(AdminPackage().can_operate) as client:
        address = await _fail(client)
        (await client.get("/admin")).assert_dont_see(PAGE)
        for gone in (PAGE, address):
            (await client.get(gone)).assert_forbidden()
        for action in ("retry", "delete"):
            (await client.post(f"{address}/{action}")).assert_forbidden()
            (await client.post(f"{PAGE}/{action}")).assert_forbidden()
        assert await client.app.queue.failed_count(connection="memory") == 1


async def test_an_app_whose_queue_keeps_no_failed_jobs() -> None:
    async with _open(driver="sync") as client:
        (await client.get(PAGE)).assert_see_text("The sync queue connection doesn't keep")


async def test_what_the_queues_have_to_do_is_shown() -> None:
    async with _open() as client:
        (await client.get(PAGE)).assert_see_text("No jobs are waiting.")
        for number in range(3):
            await client.app.queue.dispatch(send_invoice(number), queue="mail")
        await client.app.queue.dispatch(send_invoice(4), queue="mail", delay=60)
        await _driver(client).pop(("mail",))
        page = await client.get(PAGE)
        for label, text in {
            "Queue": "mail",
            "Connection": "memory",
            "Waiting": "2",
            "Delayed": "1",
            "Running": "1",
        }.items():
            page.assert_see(f'data-label="{label}">{text}<')


async def test_a_connection_that_cannot_count_is_named() -> None:
    class _Plain:
        async def push(self, envelope: Any) -> None: ...

    async with _open(queue_connections={"plain": _Plain()}) as client:
        page = await client.get(PAGE)
        page.assert_see_text("These connections can't tell what waits: plain")
        page.assert_dont_see("No jobs are waiting")


async def test_a_queue_that_goes_away_while_running_all_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _open() as client:
        for _number in range(2):
            await _fail(client)
        driver = _driver(client)
        push = driver.push

        async def _once(envelope: JobEnvelope) -> str:
            monkeypatch.setattr(driver, "push", _away)
            return await push(envelope)

        async def _away(envelope: JobEnvelope) -> str:
            raise ConnectionError("refused")

        monkeypatch.setattr(driver, "push", _once)
        (await client.post(f"{PAGE}/retry")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("1 job is back on its queue. 1 failed job is left.")
        page.assert_see_text("The first reason: ConnectionError")
        page.assert_dont_see("These connections don&#39;t answer")


async def test_a_connection_that_is_away_leaves_the_others_usable() -> None:
    class _Away(MemoryDriver):
        async def failed_jobs(self) -> list[dict[str, Any]]:
            raise ConnectionError("redis://:s3cret@host refused")

        async def latest_failed(self, limit: int) -> list[dict[str, Any]]:
            return await self.failed_jobs()

        async def flush_failed(self) -> int:
            raise ConnectionError("refused")

        async def counts(self) -> dict[str, Any]:
            raise ConnectionError("refused")

    async with _open(queue_connections={"audit": _Away()}) as client:
        await _fail(client)
        named = "These connections don't answer: audit (ConnectionError)"
        page = (await client.get(PAGE)).assert_ok().assert_see_text(named)
        page.assert_see_text("1 failed job").assert_dont_see("s3cret")
        (await client.post(f"{PAGE}/retry")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("1 job is back on its queue.")
        await _fail(client)
        (await client.post(f"{PAGE}/delete")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("1 failed job is deleted.").assert_see_text(named)


async def test_all_failed_jobs_run_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karu_admin.handlers.jobs._RETRY_BATCH", 2)
    async with _open() as client:
        for _number in range(3):
            await _fail(client)
        (await client.post(f"{PAGE}/retry")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("2 jobs are back on their queues. 1 failed job is left.")
        assert await client.app.queue.pending_count(connection="memory") == 2
        (await client.post(f"{PAGE}/retry")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("1 job is back on its queue.")
        (await client.get("/admin/history")).assert_see_text("Ran the failed jobs again")


async def test_a_job_that_cannot_run_again_does_not_stop_the_others() -> None:
    async with _open() as client:
        await _fail(client)
        address = await _fail(client)
        _driver(client)._failed[address.rsplit("/", 1)[1]]["payload"] = "{"
        (await client.post(f"{PAGE}/retry")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("1 job is back on its queue. 1 failed job is left.")
        page.assert_see_text("Some jobs can't run again. The first reason:")


async def test_all_failed_jobs_are_deleted() -> None:
    async with _open() as client:
        for _number in range(2):
            await _fail(client)
        (await client.post(f"{PAGE}/delete")).assert_redirect(PAGE)
        page = await client.get(PAGE)
        page.assert_see_text("2 failed jobs are deleted.").assert_see_text("0 failed jobs")
        page.assert_dont_see("Delete all")
        (await client.get("/admin/history")).assert_see_text("Deleted all failed jobs")
