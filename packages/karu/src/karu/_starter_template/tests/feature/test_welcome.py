"""Feature tests for the welcome page of {{app_name}}."""

from __future__ import annotations

from karu.testing import TestClient


async def test_ping_returns_ok(client: TestClient) -> None:
    resp = await client.get("/api/ping")
    resp.assert_ok().assert_json({"status": "ok", "framework": "karu"})


async def test_home_renders_welcome_inertia_page(client: TestClient) -> None:
    resp = await client.get("/")
    resp.assert_ok()
    resp.assert_inertia("Welcome").where("auth", {"user": None})


async def test_form_post_needs_csrf_and_flashes(client: TestClient) -> None:
    rejected = await client.post(
        "/greetings",  # no CSRF token
        headers={"Accept": "text/html"},
    )
    rejected.assert_status(419)
    rejected.assert_inertia("Error").where("auth", {"user": None})
    (await client.get("/")).assert_ok()
    # Like Inertia's axios client: echo the XSRF-TOKEN cookie back as a header.
    token = client.cookies["XSRF-TOKEN"]
    posted = await client.post("/greetings", headers={"X-XSRF-TOKEN": token})
    posted.assert_status(303)
    after = await client.get("/")
    after.assert_inertia("Welcome").flash("status", "Hello from Karu!")


async def test_unknown_page_renders_the_error_component(client: TestClient) -> None:
    missing = await client.get("/does-not-exist")
    missing.assert_status(404)
    missing.assert_inertia("Error").where("status", 404).where("auth", {"user": None})


async def test_inspire_command_prints_a_quote(client: TestClient) -> None:
    result = await client.command().run("inspire")
    assert result.exit_code == 0
    assert result.output.strip()
