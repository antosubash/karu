"""X-Karu-Reason diagnostics header: emitted in debug/testing, never in production."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from karu._internal.errors import ForbiddenError
from karu.app import App
from karu.auth.middleware import Authenticate
from karu.config.env import read_testing_env
from karu.crypt.encrypter import generate_key
from karu.inertia import InertiaMiddleware
from karu.options import Options, Routes
from karu.rate import Throttle
from karu.session.middleware import StartSession, ValidateCSRFToken
from karu.session.stores import MemorySessionStore
from karu.testing import TestClient
from karu.web.request import Request
from karu.web.response import Response, text


def _app(tmp_path: Path, env: dict[str, str]) -> App:
    views = tmp_path / "resources" / "views"
    views.mkdir(parents=True, exist_ok=True)
    (views / "app.html").write_text("<html><body>{{ page | safe }}</body></html>")
    (tmp_path / "public").mkdir(exist_ok=True)

    async def ok(request: Request) -> Response:
        return text("ok")

    async def forbid(request: Request) -> Response:
        raise ForbiddenError()

    async def inertia(request: Request) -> Response:
        return await request.app.inertia.render(request, "Page", {})

    def routes(router: Any) -> None:
        router.post("/submit", ok)
        router.get("/forbid", forbid)
        router.get("/page", inertia)
        router.get("/limited", ok).middleware(Throttle(max_attempts=1, decay_seconds=60.0))
        router.get("/secret", ok).middleware(Authenticate())

    def mw(stacks: Any) -> None:
        stacks.web.append(StartSession(MemorySessionStore()))
        stacks.web.append(ValidateCSRFToken())
        stacks.web.append(InertiaMiddleware())

    base = {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false", **env}
    return App(
        Options(
            env=read_testing_env(base, root=tmp_path),
            routes=Routes(web=routes),
            middleware=mw,
            inertia_version="v1",
            session_store=MemorySessionStore(),
        )
    )


async def _probe(tmp_path: Path, env: dict[str, str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    async with TestClient(_app(tmp_path, env)) as c:
        r = await c.post("/submit")
        out["csrf"] = r.headers.get("x-karu-reason")
        assert r.headers.get("x-csrf-error") == "token-mismatch"
        r = await c.get("/forbid")
        out["forbidden"] = r.headers.get("x-karu-reason")
        r = await c.get("/page", headers={"X-Inertia": "true", "X-Inertia-Version": "stale"})
        assert r.status_code == 409
        out["inertia"] = r.headers.get("x-karu-reason")
        await c.get("/limited")
        r = await c.get("/limited")
        assert r.status_code == 429
        out["throttled"] = r.headers.get("x-karu-reason")
        r = await c.get("/secret")
        out["redirect"] = r.headers.get("x-karu-reason")
        r = await c.get("/secret", headers={"Accept": "application/json"})
        assert r.status_code == 401
        out["unauth_json"] = r.headers.get("x-karu-reason")
    return out


async def test_reason_header_in_testing_mode(tmp_path: Path) -> None:
    got = await _probe(tmp_path, {"APP_ENV": "testing"})
    assert got == {
        "csrf": "csrf-session-missing",
        "forbidden": "forbidden",
        "inertia": "inertia-version-mismatch",
        "throttled": "throttled",
        "redirect": "unauthenticated",
        "unauth_json": "unauthenticated",
    }


async def test_reason_header_in_debug_mode(tmp_path: Path) -> None:
    got = await _probe(tmp_path, {"APP_ENV": "local", "APP_DEBUG": "true"})
    assert got["csrf"] == "csrf-session-missing"


async def test_reason_header_never_in_production(tmp_path: Path) -> None:
    got = await _probe(tmp_path, {"APP_ENV": "production", "APP_DEBUG": "false"})
    assert set(got.values()) == {None}


async def test_untrusted_host_reason() -> None:
    from karu.middleware.security import TrustHosts
    from karu.web.request import Request as Req

    mw = TrustHosts(["example.com"], env="production")

    async def nxt(request: Any) -> Any:
        return text("ok")

    scope = {"type": "http", "method": "GET", "path": "/", "raw_path": b"/", "query_string": b""}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    from karu._internal.errors import BadRequestError
    from karu.web.body import BoundedReceive

    req = Req(
        scope, BoundedReceive(receive, max_bytes=10, body_timeout=1.0, content_length=None),
        headers=__import__("starlette.datastructures", fromlist=["Headers"]).Headers(
            {"host": "evil.test"}
        ),
        ip="1.1.1.1", is_secure=False, host="evil.test", path="/", request_id="x",
        app=SimpleNamespace(logger=SimpleNamespace(warning=lambda *args, **fields: None)),
    )  # fmt: skip
    with pytest.raises(BadRequestError):
        await mw.handle(req, nxt)
    assert req.reason == "untrusted-host"


async def test_precognition_reason(tmp_path: Path) -> None:
    from karu._internal.errors import ValidationError
    from karu.validation import HandlePrecognition

    async def bad(request: Request) -> Response:
        raise ValidationError({"name": ["required"]})

    async def good(request: Request) -> Response:
        from karu.validation.precognition import PrecognitionShortCircuit

        raise PrecognitionShortCircuit()

    def routes(router: Any) -> None:
        router.post("/bad", bad).precognitive()
        router.post("/good", good).precognitive()

    def mw(stacks: Any) -> None:
        stacks.web.append(HandlePrecognition())

    env = read_testing_env({"APP_KEY": generate_key(), "APP_ENV": "testing"}, root=tmp_path)
    app = App(Options(env=env, routes=Routes(web=routes), middleware=mw))
    async with TestClient(app) as c:
        r = await c.post("/bad", headers={"Precognition": "true"})
        assert r.status_code == 422
        assert r.headers["x-karu-reason"] == "precognition-validation-failed"
        r = await c.post("/good", headers={"Precognition": "true"})
        assert r.status_code == 204
        assert r.headers["x-karu-reason"] == "precognition-success"
