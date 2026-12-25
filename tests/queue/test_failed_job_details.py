"""What tells one failed job from another, and what stays out of sight."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from typing import Any

import httpx2
import pytest
from console_helpers import console_ctx
from pydantic import TypeAdapter, ValidationError

import karu
from karu import App, Options, Routes
from karu.config import LogConfig, read_testing_env
from karu.httpclient import Client, HttpClientError, HttpConnectionError
from karu.httpclient._helpers import format_transport_error
from karu.log.logger import create_logger
from karu.mail import Message
from karu.queue import FailedJob, JobEnvelope, Worker, job
from karu.queue.commands import QueueFailedCommand, QueueShowCommand
from karu.routing import Router
from karu.testing import HttpFake, TestClient
from karu.web import Request, Response, text


class _Logger:
    """Keeps the context that a line of the app's log would have."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def _keep(self, event: str, **fields: Any) -> None:
        self.lines.append({"event": event, **karu.log.attrs(), **fields})

    debug = info = warning = error = exception = _keep


@job(name="send_invoice", tries=1)
async def _send_invoice(number: int, api_token: str, national_id: str) -> None:
    raise ValueError(f"no invoice {number}, password=hunter2, national_id={national_id}")


@job(name="outer")
async def _outer() -> None:
    karu.log.info("outer.ran")
    await karu.require_app().queue.dispatch(_inner())


@job(name="inner")
async def _inner() -> None:
    karu.log.info("inner.ran", job="my own")


@job(name="karu.test", tries=1)
async def _like_karus_own() -> None:
    TypeAdapter(int).validate_python({"text": "/reset-password/t0ps3cret"})


def _app(driver: str = "memory", **options: Any) -> App:
    async def dispatch(request: Request) -> Response:
        await request.app.queue.dispatch(_outer())
        return text("ok")

    def routes(r: Router) -> None:
        r.get("/", dispatch)

    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": driver}),
            jobs=(_send_invoice, _outer, _inner, _like_karus_own),
            routes=Routes(web=routes),
            **options,
        )
    )


async def _run(app: App, command: Any, *args: str) -> str:
    ctx, out = console_ctx(app, args, command=command, width=300)
    assert await command.handle(ctx) == 0
    return out.getvalue()


async def test_the_commands_show_which_job_failed_without_its_secrets() -> None:
    app = _app(log_secret_keys=("national_id",))
    async with app, app.scope():
        await app.queue.dispatch(_send_invoice(7, api_token="t0ps3cret", national_id="12345"))
        await Worker(app.queue, stop_when_empty=True).run()
        (failed,) = await app.queue.failed_jobs()
        listed = await _run(app, QueueFailedCommand())
        (record,) = json.loads(await _run(app, QueueFailedCommand(), "--json"))
        shown = await _run(app, QueueShowCommand(), failed.uuid)
    assert "no invoice 7" in listed
    assert (record["job"], record["job_id"], record["attempts"]) == (
        "send_invoice",
        failed.job_id,
        1,
    )
    assert "Traceback" in shown
    assert f"Job ID:     {failed.job_id}\n" in shown
    assert "Attempts:   1\n" in shown
    assert '"number":7' in shown
    for secret in ("hunter2", "12345", "t0ps3cret"):
        assert secret not in listed + json.dumps(record) + shown
    # Code still gets everything.
    assert failed.arguments["api_token"] == "t0ps3cret"
    assert "hunter2" in failed.exception


async def test_the_arguments_of_a_queued_mail_are_not_shown() -> None:
    app = _app()
    mail = {"text": "Open /reset-password/t0ps3cret"}
    with pytest.raises(ValidationError, match="t0ps3cret") as quoted:
        TypeAdapter(int).validate_python(mail)
    async with app, app.scope():
        driver = app.queue.use("memory")
        await driver.push(JobEnvelope(id="", job_name="karu.mail.send", payload=mail))
        uuid = await driver.fail(*await driver.pop(("default",)), quoted.value)
        printed = await _run(app, QueueShowCommand(), uuid)
        printed += await _run(app, QueueFailedCommand())
        printed += await _run(app, QueueFailedCommand(), "--json")
    assert "t0ps3cret" not in printed
    assert "can have private links" in printed
    assert "int_type" in printed


async def test_the_log_does_not_quote_the_input_of_karus_own_jobs() -> None:
    out = io.StringIO()
    app = _app(logger=create_logger(LogConfig(format="json"), stream=out))
    async with app, app.scope():
        await app.queue.dispatch(_like_karus_own())
        await Worker(app.queue, stop_when_empty=True).run()
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    (failed,) = [line for line in lines if line["event"] == "queue.job.failed"]
    assert "int_type" in failed["error"]
    assert "t0ps3cret" not in out.getvalue()


def test_an_unreadable_queued_mail_is_not_quoted_in_its_error() -> None:
    with pytest.raises(ValueError, match="text: Input should be a valid string") as unreadable:
        Message.from_json_dict({"text": ["/reset-password/t0ps3cret"]})
    assert "t0ps3cret" not in str(unreadable.value)


async def test_a_failed_job_hides_every_value_that_the_log_hides() -> None:
    failed = FailedJob("u", "c", "q", "", None, request_id="req-1")
    assert failed.without_secrets().request_id == "req-1"
    assert failed.without_secrets(("request_id",)).request_id != "req-1"
    # The names of the record's own fields say nothing about secrets.
    assert replace(failed, request_id=None).without_secrets(
        ("request_id", "arguments", "exception")
    ) == replace(failed, request_id=None)


async def test_stored_control_characters_do_not_reach_the_terminal() -> None:
    app = _app()
    async with app, app.scope():
        driver = app.queue.use("memory")
        await driver.push(
            JobEnvelope(id="i\x9b2J", job_name="n\x9b2J", payload={}, request_id="r\x9b2J")
        )
        uuid = await driver.fail(*await driver.pop(("default",)), ValueError("e\x9b2J"))
        printed = await _run(app, QueueShowCommand(), uuid)
        printed += await _run(app, QueueFailedCommand(), "--json")
    assert "i2J" in printed
    assert "\x9b" not in printed


async def test_log_lines_of_a_job_name_the_job_and_the_request() -> None:
    logger = _Logger()
    app = _app(logger=logger)
    async with TestClient(app) as client:
        await client.get("/", headers={"X-Request-Id": "req-1"})
        await Worker(app.queue, stop_when_empty=True).run()
    (outer,) = [line for line in logger.lines if line["event"] == "outer.ran"]
    (inner,) = [line for line in logger.lines if line["event"] == "inner.ran"]
    assert (outer["job"], outer["request_id"]) == ("outer", "req-1")
    assert (inner["job"], inner["request_id"]) == ("my own", "req-1")
    assert outer["job_id"] and inner["job_id"]
    assert outer["job_id"] != inner["job_id"]


def test_the_request_of_a_job_is_stored_with_it() -> None:
    stored = JobEnvelope(id="1", job_name="x", payload={}, request_id="req-1").to_dict()
    assert JobEnvelope.from_dict(stored).request_id == "req-1"
    del stored["request_id"]
    assert JobEnvelope.from_dict(stored).request_id is None


async def test_http_errors_name_the_host_but_not_the_rest_of_the_url() -> None:
    url = "https://alice:pw@merchant.example:8443/hooks/s3cret?key=s3cret"
    with HttpFake() as fake:
        fake.fake("*", HttpFake.response(status=500))
        response = await Client().post(url)
        with pytest.raises(HttpClientError) as failed:
            response.ensure_successful()
    assert str(failed.value) == (
        "HTTP request failed with status 500 (POST merchant.example:8443)."
    )


async def test_connection_errors_name_the_host_too() -> None:
    with pytest.raises(HttpConnectionError) as failed:
        await Client().get("http://127.0.0.1:1/hooks/s3cret?key=s3cret")
    assert "(GET 127.0.0.1:1)" in str(failed.value)
    assert "s3cret" not in str(failed.value)


def test_a_connection_error_names_the_host_that_failed_after_a_redirect() -> None:
    error = httpx2.ConnectError("boom", request=httpx2.Request("GET", "https://b.test/s3cret"))
    named = format_transport_error(error, "GET", "https://a.test/")
    assert str(named) == "boom (GET b.test)"
