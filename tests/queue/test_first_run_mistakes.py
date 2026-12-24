"""Mistakes a new app makes with the queue and scheduler are reported, not left to bite later."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest

from karu import App, Options
from karu._boot_runtime import AppErrorReporter
from karu._internal.payload import check_payload
from karu.config import read_testing_env
from karu.event import ListenerRegistration
from karu.queue import job

ran: list[str] = []


@job
@dataclass
class Deliver:
    hook: str

    async def handle(self) -> None:
        ran.append(self.hook)
        if self.hook.startswith("bad"):
            raise RuntimeError(f"{self.hook} is down")


@job
async def deliver_all(hooks: list[str]) -> None:
    from karu._internal.scope import require_app

    for hook in hooks:
        await require_app("test").queue.dispatch(Deliver(hook))


@job
async def remind(user_id: int, on: date | None = None) -> None:
    ran.append(f"{user_id!r} {on!r}")


@dataclass
class Saved:
    name: str


@pytest.fixture
async def app(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[App]:
    ran.clear()
    reported: list[BaseException] = []
    application = App(
        Options(
            env=read_testing_env(),
            jobs=(Deliver, deliver_all, remind),
        )
    )
    application.reported = reported  # ty: ignore[missing-attribute]
    monkeypatch.setattr(AppErrorReporter, "report", _collect(reported))
    async with application, application.scope():
        yield application


def _collect(into: list[BaseException]) -> Any:
    async def report(_self: Any, exc: BaseException, **_: Any) -> None:
        into.append(exc)

    return report


def _errors(app: Any) -> list[str]:
    return [str(exc) for exc in app.reported]


# --- the sync queue after a commit ----------------------------------------------------------


async def test_a_failing_sync_job_does_not_fail_a_committed_write(app: App) -> None:
    async def send(event: Saved) -> None:
        for hook in ("one", "bad-two", "three"):
            await app.queue.dispatch(Deliver(hook))

    app.events.listen_after_commit(Saved, send)
    async with app.db.transaction():
        await app.events.dispatch(Saved("x"))
    assert ran == ["one", "bad-two", "three"]
    assert _errors(app) == ["bad-two is down"]


async def test_a_deferred_dispatch_reports_its_failure(app: App) -> None:
    async with app.db.transaction():
        await app.queue.dispatch(Deliver("bad"), after_commit=True)
        await app.queue.bulk([Deliver("bad-bulk"), Deliver("ok")], after_commit=True)
        await app.queue.dispatch_chain([Deliver("bad-chain")], after_commit=True)
    assert ran == ["bad", "bad-bulk", "ok", "bad-chain"]
    assert _errors(app) == ["bad is down", "bad-bulk is down", "bad-chain is down"]


async def test_a_queued_listener_that_fails_is_reported(app: App) -> None:
    async def explode(event: Saved) -> None:
        raise RuntimeError("listener failed")

    app.events.add(
        ListenerRegistration(Saved, explode, after_commit=True, queued=True, name="explode")
    )
    async with app.db.transaction():
        await app.events.dispatch(Saved("x"))
    assert _errors(app) == ["listener failed"]


async def test_a_sync_job_still_raises_to_a_caller_that_can_act(app: App) -> None:
    with pytest.raises(RuntimeError, match="bad is down"):
        await app.queue.dispatch(Deliver("bad"))
    with pytest.raises(RuntimeError, match="bad is down"):
        async with app.db.transaction():
            await app.queue.dispatch(Deliver("bad"), after_commit=False)


async def test_a_job_queued_after_a_commit_sees_the_failures_of_its_own_jobs(app: App) -> None:
    async with app.db.transaction():
        await app.queue.dispatch(deliver_all(["bad", "never"]), after_commit=True)
    assert ran == ["bad"]  # the outer job failed at its first dispatch, and is what is reported
    assert _errors(app) == ["bad is down"]


async def test_a_new_transaction_after_a_commit_still_gets_the_error(app: App) -> None:
    async def save_more() -> None:
        async with app.db.transaction():
            await app.queue.dispatch(Deliver("bad"), after_commit=False)

    with pytest.raises(RuntimeError, match="bad is down"):
        async with app.db.transaction() as tx:
            tx.after_commit(save_more)
    assert _errors(app) == []


async def test_a_queued_event_with_a_wrong_field_does_not_fail_a_committed_write(
    app: App,
) -> None:
    async def keep(event: Saved) -> None:
        ran.append(repr(event.name))

    app.events.add(ListenerRegistration(Saved, keep, after_commit=True, queued=True, name="keep"))
    async with app.db.transaction():
        await app.events.dispatch(Saved(7))  # ty: ignore[invalid-argument-type]
    assert ran == ["7"]


# --- job arguments ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: Deliver(12), "hook"),  # ty: ignore[invalid-argument-type]
        (lambda: remind("abc"), "user_id"),  # ty: ignore[invalid-argument-type]
        (lambda: remind(None), "user_id"),  # ty: ignore[invalid-argument-type]
        (lambda: remind(), "user_id"),  # ty: ignore[missing-argument]
        (lambda: remind(1, when="now"), "when"),  # ty: ignore[unknown-argument]
    ],
)
async def test_a_job_with_wrong_arguments_is_refused_on_dispatch(
    app: App, make: Any, message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        await app.queue.dispatch(make())
    assert ran == []


async def test_arguments_that_convert_are_accepted(app: App) -> None:
    await app.queue.dispatch(remind("5", on=date(2026, 1, 2)))  # ty: ignore[invalid-argument-type]
    await app.queue.dispatch(remind(6))
    assert ran == ["5 datetime.date(2026, 1, 2)", "6 None"]


async def test_a_secret_argument_is_not_repeated_in_the_error(app: App) -> None:
    with pytest.raises(TypeError) as caught:
        await app.queue.dispatch(remind("hunter2"))  # ty: ignore[invalid-argument-type]
    assert "hunter2" not in str(caught.value)


def test_a_dict_job_without_a_signature_is_not_checked() -> None:
    class Payload(dict[str, int]):
        pass

    check_payload(Payload, {"a": 1})


@job
async def keyed(counts: dict[str, int]) -> None:
    return None


def test_the_error_names_the_argument_and_nothing_from_its_value() -> None:
    with pytest.raises(TypeError) as caught:
        check_payload(keyed, {"counts": {"ada@example.com": "sk-live-1"}})
    assert str(caught.value) == "counts: expected dict[str, int]"
