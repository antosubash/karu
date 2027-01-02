"""Tests for HttpFake.fake validation, QueueFake.assert_pushed_on, and assert_unprocessable."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu import App, Options, Routes, httpclient
from karu.config import read_testing_env
from karu.queue import Job, MemoryDriver, QueueManager
from karu.testing import HttpFake, QueueFake, TestClient
from karu.web import Request
from karu.web.response import json_response

# ---------------------------------------------------------------------------
# 1. HttpFake.fake() responder validation
# ---------------------------------------------------------------------------


def test_http_fake_rejects_http_fake_from_sequence_in_dict() -> None:
    pattern = r"http\.sequence\(\[\.\.\.\], pattern='https://api\.test/\*'\)"
    with HttpFake() as http, pytest.raises(TypeError, match=pattern):
        bad: Any = {"https://api.test/*": http.sequence([http.response({"ok": True})])}
        http.fake(bad)


def test_http_fake_rejects_http_fake_as_single_value() -> None:
    pattern = r"http\.sequence\(\[\.\.\.\], pattern='https://api\.test/\*'\)"
    with HttpFake() as http, pytest.raises(TypeError, match=pattern):
        bad: Any = http.sequence([http.response({"ok": True})])
        http.fake("https://api.test/*", bad)


@pytest.mark.parametrize("bad_value", [{"ok": True}, "plain text", 42, None])
def test_http_fake_rejects_unsupported_responder_types(bad_value: Any) -> None:
    with HttpFake() as http:
        with pytest.raises(TypeError, match=r"httpx2\.Response or callable"):
            http.fake({"https://api.test/*": bad_value})
        if bad_value is not None:
            with pytest.raises(TypeError, match=r"httpx2\.Response or callable"):
                http.fake("https://api.test/*", bad_value)


def test_http_fake_mapping_does_not_partially_register_on_error() -> None:
    with HttpFake() as http:
        bad: Any = {
            "https://good.test/*": http.response({"ok": True}),
            "https://bad.test/*": {"not": "a response"},
        }
        with pytest.raises(TypeError):
            http.fake(bad)
        assert http._rules == []


def test_http_fake_mapping_rejects_second_argument() -> None:
    with HttpFake() as http, pytest.raises(TypeError, match="does not accept a second argument"):
        http.fake({"https://api.test/*": http.response("ok")}, http.response("extra"))


async def test_http_fake_accepts_response_and_callable_responders() -> None:
    with HttpFake() as http:
        http.fake(
            {
                "https://static.test/*": http.response({"kind": "static"}),
                "https://dynamic.test/*": lambda req: httpx2.Response(
                    200, json={"path": req.url.path}
                ),
            }
        )
        assert await httpclient.get_json("https://static.test/a") == {"kind": "static"}
        assert await httpclient.get_json("https://dynamic.test/hello") == {"path": "/hello"}


# ---------------------------------------------------------------------------
# 2. QueueFake.assert_pushed_on() optional predicate
# ---------------------------------------------------------------------------


@dataclass
class _SendInvoice(Job):
    invoice_id: int
    urgent: bool = False

    async def handle(self) -> None:
        return None


async def test_queue_fake_assert_pushed_on_with_predicate() -> None:
    manager = QueueManager(default="memory", drivers={"memory": MemoryDriver()})
    manager.register_job(_SendInvoice)
    with QueueFake(manager) as fake:
        await manager.dispatch(_SendInvoice(invoice_id=101, urgent=False), queue="billing")
        await manager.dispatch(_SendInvoice(invoice_id=202, urgent=True), queue="priority")

        # Without predicate
        fake.assert_pushed_on("billing", _SendInvoice)
        fake.assert_pushed_on("priority", _SendInvoice)

        # With matching predicate on the right queue
        fake.assert_pushed_on("billing", _SendInvoice, lambda j: j.invoice_id == 101)
        fake.assert_pushed_on("priority", _SendInvoice, lambda j: j.urgent is True)

        # Job exists on the queue, but predicate fails -> clear diagnostic message
        with pytest.raises(
            AssertionError,
            match=r"saw 1 on that queue, none matched predicate",
        ):
            fake.assert_pushed_on("billing", _SendInvoice, lambda j: j.urgent is True)

        # Job matches predicate on a different queue, not on the asserted queue
        with pytest.raises(
            AssertionError,
            match=r"Expected job _SendInvoice matching predicate to be pushed on queue 'emails'",
        ):
            fake.assert_pushed_on("emails", _SendInvoice, lambda j: j.invoice_id == 101)

        # No job on the queue without predicate
        with pytest.raises(
            AssertionError,
            match=r"Expected job _SendInvoice to be pushed on queue 'emails'",
        ):
            fake.assert_pushed_on("emails", _SendInvoice)


# ---------------------------------------------------------------------------
# 3. TestResponse.assert_unprocessable()
# ---------------------------------------------------------------------------


async def test_response_assert_unprocessable() -> None:
    def _routes(r: Any) -> None:
        async def bad(req: Request) -> Any:
            del req
            return json_response({"errors": {"email": ["invalid"]}}, status=422)

        async def ok(req: Request) -> Any:
            del req
            return json_response({"ok": True}, status=200)

        r.post("/submit", bad)
        r.get("/ok", ok)

    app = App(Options(routes=Routes(api=_routes)))
    async with TestClient(app) as client:
        res = await client.post("/api/submit")
        chained = res.assert_unprocessable()
        assert chained is res

        ok_res = await client.get("/api/ok")
        with pytest.raises(AssertionError, match="Expected HTTP status 422, got 200"):
            ok_res.assert_unprocessable()


# ---------------------------------------------------------------------------
# 4. TestResponse.diagnostics() HTML 500 error extraction
# ---------------------------------------------------------------------------


async def test_diagnostics_extracts_readable_html_error_summary() -> None:
    def _routes(r: Any) -> None:
        async def boom(req: Request) -> Any:
            del req
            raise RuntimeError("database connection refused on shard-7")

        r.get("/boom", boom)

    app = App(Options(env=read_testing_env({"APP_DEBUG": "true"}), routes=Routes(web=_routes)))
    async with TestClient(app) as client:
        res = await client.get("/boom")
        with pytest.raises(AssertionError) as ei:
            res.assert_ok()
        msg = str(ei.value)
        assert "RuntimeError" in msg
        assert "database connection refused on shard-7" in msg
        assert "<style>" not in msg


# ---------------------------------------------------------------------------
# 5. HttpFake.response() positional status & body=None
# ---------------------------------------------------------------------------


def test_http_fake_response_accepts_positional_status_and_none_body() -> None:
    from karu.testing.httpclient import HttpFake

    res_json = HttpFake.response({"ok": True}, 202)
    assert res_json.status_code == 202
    assert res_json.json() == {"ok": True}

    res_empty = HttpFake.response(None, 204)
    assert res_empty.status_code == 204
    assert res_empty.text == ""

    res_text = HttpFake.response("created", 201)
    assert res_text.status_code == 201
    assert res_text.text == "created"


# ---------------------------------------------------------------------------
# 6. contract_app_structure allows app/settings.py
# ---------------------------------------------------------------------------


def test_contract_app_structure_allows_top_level_settings(tmp_path: Path) -> None:
    from karu.testing.contracts import contract_app_structure

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "settings.py").write_text("SETTINGS = ()\n", encoding="utf-8")
    app = App(Options(env=read_testing_env(), base_path=tmp_path))
    contract_app_structure(app)
