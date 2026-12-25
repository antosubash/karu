"""Round-5 DX fixes: JSON assertions (ledger#11), Inertia test ergonomics (classroom#3, #11)."""

from __future__ import annotations

from pathlib import Path

import pytest

from karu._internal.errors import NotFoundError
from karu.app import App
from karu.config.env import read_testing_env
from karu.inertia import InertiaMiddleware
from karu.middleware import MiddlewareStacks
from karu.options import Options, Routes
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Request, Response, json_response


def _json_app() -> Options:
    async def envelope(req: Request) -> Response:
        del req
        return json_response(
            {
                "error": {"code": "invalid", "fields": {"lines.1.account_id": ["required"]}},
                "data": [{"id": 1, "name": "a", "tags": ["x"]}, {"id": 2, "name": "b"}],
            },
            status=422,
        )

    def routes(r: Router) -> None:
        r.post("/ledger", envelope)

    return Options(routes=Routes(api=routes))


# ---------------------------------------------------------------------------
# ledger#11
# ---------------------------------------------------------------------------


async def test_validation_errors_with_custom_envelope_key() -> None:
    async with TestClient(_json_app()) as client:
        res = await client.post_json("/api/ledger", {})
        res.assert_validation_errors(["lines.1.account_id"], response_key="error.fields")
        res.assert_validation_errors(
            {"lines.1.account_id": "required"}, response_key=["error", "fields"]
        )
        with pytest.raises(AssertionError, match="errors"):
            res.assert_validation_errors(["lines.1.account_id"])


async def test_json_path_escapes_and_list_paths() -> None:
    async with TestClient(_json_app()) as client:
        res = await client.post_json("/api/ledger", {})
        res.assert_json_path(r"error.fields.lines\.1\.account_id", ["required"])
        res.assert_json_path(["error", "fields", "lines.1.account_id"], ["required"])
        res.assert_json_path(["data", 1, "id"], 2)
        res.assert_json_count(2, ["data"])
        res.assert_json_missing_path("error.detail")
        with pytest.raises(AssertionError):
            res.assert_json_missing_path("error.code")


async def test_json_subset_and_fragment() -> None:
    async with TestClient(_json_app()) as client:
        res = await client.post_json("/api/ledger", {})
        res.assert_json_subset({"error": {"code": "invalid"}})
        res.assert_json_subset({"id": 1}, path="data.0")
        res.assert_json_fragment({"id": 2, "name": "b"})
        with pytest.raises(AssertionError):
            res.assert_json_fragment({"id": 2, "name": "a"})
        with pytest.raises(AssertionError):
            res.assert_json_subset({"error": {"code": "other"}})


# ---------------------------------------------------------------------------
# classroom#3: InertiaMiddleware(render_errors=True) keeps X-Karu-Reason, answers JSON with JSON
# ---------------------------------------------------------------------------


def _inertia_app(tmp_path: Path, *, version: str | None = "v1") -> App:
    views = tmp_path / "resources" / "views"
    views.mkdir(parents=True)
    (views / "app.html").write_text(
        "<!doctype html><html><head>{{ inertia_head }}</head><body>{{ inertia_body }}</body></html>"
    )
    (tmp_path / "public").mkdir()

    async def home(request: Request) -> Response:
        return await request.app.inertia.render(request, "Home", {"title": "hi", "posts": [1, 2]})

    async def missing(request: Request) -> Response:
        del request
        raise NotFoundError("Nope")

    async def submit(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    def routes(r: Router) -> None:
        r.get("/", home)
        r.get("/missing", missing)
        r.middleware(ValidateCSRFToken()).group(lambda g: g.post("/submit", submit))

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(MemorySessionStore()))
        stacks.web.append(InertiaMiddleware(render_errors=True))

    return App(
        Options(
            env=read_testing_env(root=tmp_path),
            routes=Routes(web=routes),
            middleware=mw,
            inertia_version=version,
        )
    )


async def test_render_errors_keeps_reason_and_respects_json_clients(tmp_path: Path) -> None:
    async with TestClient(_inertia_app(tmp_path)) as client:
        # CSRF failures are 403 or 419 depending on the framework version; the reason code is
        # "csrf-token-mismatch" or "csrf-session-missing" (no session cookie sent).
        as_json = await client.post("/submit", headers={"Accept": "application/json"})
        assert as_json.status_code in (403, 419)
        assert as_json.headers["X-Karu-Reason"].startswith("csrf-")
        assert as_json.headers["content-type"].startswith("application/json")

        as_html = await client.post("/submit", headers={"Accept": "text/html"})
        assert as_html.status_code in (403, 419)
        assert as_html.headers["X-Karu-Reason"].startswith("csrf-")
        as_html.assert_header("X-CSRF-Error")
        as_html.assert_inertia("Error").where("status", as_html.status_code)

        visit = await client.inertia().get("/missing")
        visit.assert_status(404).assert_header("X-Karu-Reason", "not-found")
        visit.assert_inertia("Error").where("status", 404)


# ---------------------------------------------------------------------------
# classroom#11: client.inertia() and readable assert_inertia failures
# ---------------------------------------------------------------------------


async def test_client_inertia_sends_version_and_partial_headers(tmp_path: Path) -> None:
    async with TestClient(_inertia_app(tmp_path)) as client:
        res = await client.inertia().get("/")
        res.assert_ok().assert_header("X-Inertia", "true")
        res.assert_inertia("Home").where("title", "hi")

        partial = await client.inertia(component="Home", only=["posts"]).get("/")
        partial.assert_inertia("Home").where("posts", [1, 2]).missing("title")

        positional = await client.inertia("Home", only=["posts"]).get("/")
        positional.assert_inertia("Home").where("posts", [1, 2]).missing("title")

        excluded = await client.inertia("Home", except_=["title"]).get("/")
        excluded.assert_inertia("Home").where("posts", [1, 2]).missing("title")

        with pytest.raises(TypeError, match="component"):
            client.inertia(only="posts")


async def test_assert_inertia_failure_explains_409_and_component_mismatch(tmp_path: Path) -> None:
    async with TestClient(_inertia_app(tmp_path)) as client:
        stale = await client.get("/", headers={"X-Inertia": "true", "X-Inertia-Version": "old"})
        with pytest.raises(AssertionError, match=r"409.*X-Inertia-Location.*version"):
            stale.assert_inertia("Home")

        res = await client.inertia().get("/")
        with pytest.raises(AssertionError, match=r"'Other'.*'Home'.*posts.*title"):
            res.assert_inertia("Other")
