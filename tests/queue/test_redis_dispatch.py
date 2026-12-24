"""Regression tests for Round-3 DX issues from karu-dispatch-redis (DISP-001..DISP-008)."""

from __future__ import annotations

import importlib.util
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel
from rich.console import Console as RichConsole

from karu import App, Options, Routes
from karu.cache.commands import CacheClearCommand, CachePruneCommand
from karu.cache.stores_extra import DiscardStore
from karu.config.env import Env, read_testing_env
from karu.console import parse_params
from karu.console.builtin import default_commands
from karu.console.command import ConsoleContext
from karu.event.commands import EventListCommand
from karu.event.dispatcher import ListenerRegistration
from karu.queue import MemoryDriver, QueueError, QueueManager, job
from karu.queue.commands import QueueFailedCommand, QueueRetryCommand, QueueWorkCommand
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.schedule import Schedule
from karu.schedule.commands import ScheduleListCommand
from karu.testing import TestClient
from karu.validation import validate_request
from karu.web import Request, Response
from karu.web.response import json_response


def _console_ctx(
    app: Any,
    args: tuple[str, ...] = (),
    *,
    width: int = 80,
    force_terminal: bool = False,
    command: Any,
) -> tuple[ConsoleContext, io.StringIO]:
    buf = io.StringIO()
    ctx = ConsoleContext(
        app=app,
        params=parse_params(command, args),
        console=RichConsole(
            file=buf,
            width=width,
            force_terminal=force_terminal,
            no_color=True,
        ),
    )
    return ctx, buf


# ---------------------------------------------------------------------------
# DISP-001: CACHE_DRIVER=discard boots cleanly and binds DiscardStore
# ---------------------------------------------------------------------------


async def test_cache_driver_discard_boots_and_drops_writes() -> None:
    app = App(Options(env=Env(read_testing_env({"CACHE_DRIVER": "discard"}).as_dict())))
    assert isinstance(app.cache.use().store, DiscardStore)
    assert await app.cache.put("k", "value", ttl=60) is True
    assert await app.cache.get("k") is None
    assert await app.cache.get("k", "fallback") == "fallback"
    assert await app.cache.flush() == 0
    assert await app.cache.prune() == 0

    ctx_clear, buf_clear = _console_ctx(app, command=CacheClearCommand())
    assert await CacheClearCommand().handle(ctx_clear) == 0
    assert "Cleared 0 cache entries" in buf_clear.getvalue()

    ctx_prune, buf_prune = _console_ctx(app, command=CachePruneCommand())
    assert await CachePruneCommand().handle(ctx_prune) == 0
    assert "Pruned 0 expired entries" in buf_prune.getvalue()


# ---------------------------------------------------------------------------
# DISP-002: App.__init__ preserves explicit name on non-queued listeners
# ---------------------------------------------------------------------------


async def test_non_queued_listener_preserves_name() -> None:
    @dataclass(frozen=True, slots=True)
    class OrderPlaced:
        order_id: int

    async def on_order_placed_audit(event: OrderPlaced) -> None:
        del event

    async def on_order_placed_email(event: OrderPlaced) -> None:
        del event

    opts = Options(
        listeners=(
            ListenerRegistration(
                OrderPlaced,
                on_order_placed_audit,
                after_commit=False,
                queued=False,
                name="dispatch.audit_order",
            ),
            ListenerRegistration(
                OrderPlaced,
                on_order_placed_email,
                after_commit=True,
                queued=True,
                queue="mail",
                name="dispatch.email_order_confirmation_notification",
            ),
        )
    )
    async with TestClient(opts) as client:
        regs = client.app.events.registrations()
        assert [reg.name for reg in regs] == [
            "dispatch.audit_order",
            "dispatch.email_order_confirmation_notification",
        ]
        ctx, buf = _console_ctx(client.app, ("--json",), command=EventListCommand())
        assert await EventListCommand().handle(ctx) == 0
        payload = json.loads(buf.getvalue())
        assert payload[0]["listener"] == "dispatch.audit_order"
        assert payload[0]["after_commit"] is False
        assert payload[0]["queued"] is False
        assert payload[1]["listener"] == "dispatch.email_order_confirmation_notification"
        assert payload[1]["after_commit"] is True
        assert payload[1]["queued"] is True
        assert payload[1]["queue"] == "mail"


# ---------------------------------------------------------------------------
# DISP-003 & DISP-004: queue:failed 80-col TTY layout & queue:retry QueueError
# ---------------------------------------------------------------------------


async def test_queue_failed_tty_and_retry_missing_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @job(tries=1)
    @dataclass(slots=True)
    class DispatchChargeJob:
        order_id: int

        async def handle(self) -> None:
            raise RuntimeError("gateway timeout while charging order")

    drv = MemoryDriver()
    mgr = QueueManager({"redis": drv}, default="redis")
    mgr.register_job(DispatchChargeJob)

    class _AppStub:
        queue = mgr

    app = _AppStub()
    await mgr.dispatch(DispatchChargeJob(42))

    work_ctx, _ = _console_ctx(app, ("--stop-when-empty",), command=QueueWorkCommand())
    assert await QueueWorkCommand().handle(work_ctx) == 0

    failed = await drv.failed_jobs()
    assert len(failed) == 1
    fail_uuid = str(failed[0]["uuid"])

    tty_ctx, tty_buf = _console_ctx(
        app, width=80, force_terminal=True, command=QueueFailedCommand()
    )
    assert await QueueFailedCommand().handle(tty_ctx) == 0
    tty_out = tty_buf.getvalue()
    assert fail_uuid in tty_out
    assert "DispatchChargeJob" in tty_out
    assert "redis" in tty_out
    assert "default" in tty_out
    assert "gateway timeout while charging order" in tty_out
    assert "┃┃" not in tty_out
    assert f"{fail_uuid[:20]}" in tty_out

    # Unknown UUID exits 1 with clean ERROR line instead of uncaught traceback.
    retry_missing_ctx, retry_missing_buf = _console_ctx(
        app, ("does-not-exist",), command=QueueRetryCommand()
    )
    assert await QueueRetryCommand().handle(retry_missing_ctx) == 1
    err_out = retry_missing_buf.getvalue()
    assert "ERROR" in err_out
    assert "does-not-exist" in err_out
    assert "not found" in err_out
    assert "Traceback" not in err_out

    # QueueError raised during `queue:retry all` is also handled cleanly.
    async def _fail_retry(fail_id: str, *, connection: str | None = None) -> Any:
        del connection
        raise QueueError(f"Unique lock held for {fail_id!r}.")

    monkeypatch.setattr(mgr, "retry_failed", _fail_retry)
    retry_all_ctx, retry_all_buf = _console_ctx(app, ("all",), command=QueueRetryCommand())
    assert await QueueRetryCommand().handle(retry_all_ctx) == 1
    assert "ERROR" in retry_all_buf.getvalue()
    assert "Unique lock held" in retry_all_buf.getvalue()
    assert "Traceback" not in retry_all_buf.getvalue()


# ---------------------------------------------------------------------------
# DISP-005: cache:clear and cache:prune registered without sqlalchemy
# ---------------------------------------------------------------------------


async def test_cache_commands_registered_without_sqlalchemy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_find_spec = importlib.util.find_spec

    def _hide_sqlalchemy(name: str, package: str | None = None) -> Any:
        if name == "sqlalchemy":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", _hide_sqlalchemy)
    names = {cmd.name for cmd in default_commands()}
    assert "cache:clear" in names
    assert "cache:prune" in names
    assert "migrate" not in names

    app = App(Options(env=Env(read_testing_env({"CACHE_DRIVER": "memory"}).as_dict())))
    await app.cache.put("a", 1, ttl=60)
    ctx_clear, buf_clear = _console_ctx(app, command=CacheClearCommand())
    assert await CacheClearCommand().handle(ctx_clear) == 0
    assert "Cleared" in buf_clear.getvalue()
    assert await app.cache.get("a") is None


# ---------------------------------------------------------------------------
# DISP-006: event:list --json / no-wrap & schedule:list Cron/Overlap/Filters
# ---------------------------------------------------------------------------


async def test_event_and_schedule_list_formatting_and_filters() -> None:
    @dataclass(frozen=True, slots=True)
    class InvoiceDispatched:
        id: int

    async def handler(event: InvoiceDispatched) -> None:
        del event

    def _schedule(s: Schedule) -> None:
        (
            s.call(lambda: None)
            .every_minute()
            .name("maintenance-skipped")
            .skip(lambda: True)
            .without_overlapping()
            .description("Runs only when maintenance mode is off")
        )
        s.call(lambda: None).cron("0 9 * * 1-5").name("weekday-report").when(lambda: True).between(
            "09:00", "17:00"
        )
        s.call(lambda: None).hourly().name("plain-hourly")

    opts = Options(
        listeners=(
            ListenerRegistration(
                InvoiceDispatched,
                handler,
                name="dispatch.email_order_confirmation_notification",
            ),
        ),
        schedule=_schedule,
    )
    async with TestClient(opts) as client:
        ev_tty_ctx, ev_tty_buf = _console_ctx(
            client.app, width=80, force_terminal=True, command=EventListCommand()
        )
        assert await EventListCommand().handle(ev_tty_ctx) == 0
        ev_tty_out = ev_tty_buf.getvalue()
        assert "dispatch.email_order_confirmation_notification" in ev_tty_out
        assert "…" not in ev_tty_out

        ev_json_ctx, ev_json_buf = _console_ctx(client.app, ("--json",), command=EventListCommand())
        assert await EventListCommand().handle(ev_json_ctx) == 0
        ev_json = json.loads(ev_json_buf.getvalue())
        assert ev_json == [
            {
                "event": InvoiceDispatched.__qualname__,
                "listener": "dispatch.email_order_confirmation_notification",
                "after_commit": False,
                "queued": False,
                "queue": "-",
                "connection": "-",
            }
        ]

        sc_tty_ctx, sc_tty_buf = _console_ctx(
            client.app, width=80, force_terminal=True, command=ScheduleListCommand()
        )
        assert await ScheduleListCommand().handle(sc_tty_ctx) == 0
        sc_tty_out = sc_tty_buf.getvalue()
        assert "* * * * *" in sc_tty_out
        assert "no-overlap" in sc_tty_out
        assert "Filters" in sc_tty_out
        assert "skip" in sc_tty_out
        assert "when,between(09:00-17:00)" in sc_tty_out
        assert "Runs only when maintenance mode is off" in sc_tty_out
        assert "—" in sc_tty_out

        sc_json_ctx, sc_json_buf = _console_ctx(
            client.app, ("--json",), command=ScheduleListCommand()
        )
        assert await ScheduleListCommand().handle(sc_json_ctx) == 0
        sc_json = json.loads(sc_json_buf.getvalue())
        by_name = {item["name"]: item for item in sc_json}
        assert by_name["maintenance-skipped"]["filters"] == ["skip"]
        assert by_name["maintenance-skipped"]["overlap"] == "no-overlap"
        assert by_name["maintenance-skipped"]["cron"] == "* * * * *"
        assert by_name["weekday-report"]["filters"] == ["when", "between(09:00-17:00)"]
        assert by_name["plain-hourly"]["filters"] == []
        for item in sc_json:
            assert {"cron", "name", "next_due", "overlap", "description", "filters"} <= item.keys()


# ---------------------------------------------------------------------------
# DISP-007: validate_request hints when (model_cls, request) are swapped
# ---------------------------------------------------------------------------


async def test_validate_request_swapped_args_hint() -> None:
    class OrderPayload(BaseModel):
        sku: str

    def _api(router: Router) -> None:
        async def ok_route(request: Request) -> Response:
            payload = await validate_request(request, OrderPayload)
            return json_response({"sku": payload.sku})

        router.post("/ok", ok_route)

    async with TestClient(Options(routes=Routes(web=None, api=_api))) as client:
        ok_res = await client.post("/api/ok", json={"sku": "ABC-1"})
        ok_res.assert_ok()
        assert ok_res.json() == {"sku": "ABC-1"}

        with pytest.raises(
            TypeError,
            match=r"validate_request expects \(request, model_cls\), not \(model_cls, request\)",
        ):
            await validate_request(OrderPayload, cast(Any, object()))


# ---------------------------------------------------------------------------
# DISP-008: --api scaffold .env.example includes Redis, Mail, server, extras
# ---------------------------------------------------------------------------


def test_api_scaffold_env_example_hints(tmp_path: Path) -> None:
    target = scaffold_app("dispatch_check", dest_dir=tmp_path, api=True)
    env_example = (target / ".env.example").read_text(encoding="utf-8")
    for line in (
        "# SERVER_HOST=127.0.0.1",
        "# SERVER_PORT=8000",
        "# REDIS_URL=redis://127.0.0.1:6379/0",
        "# MAIL_MAILER=log",
        "# MAIL_HOST=127.0.0.1",
        "# MAIL_PORT=587",
        "# MAIL_START_TLS=false",
        "# MAIL_FROM_ADDRESS=noreply@example.com",
        "# MAIL_FROM_NAME=dispatch_check",
    ):
        assert line in env_example
    for extra in ("redis", "mail", "schedule", "testing"):
        assert extra in env_example
