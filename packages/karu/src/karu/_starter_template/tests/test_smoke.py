"""Smoke tests for {{app_name}}."""

from __future__ import annotations

from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient

from app.bootstrap import create_options


def _testing_options():
    return create_options(
        env=read_testing_env(
            {
                "APP_NAME": "{{app_name}}",
                "APP_KEY": generate_key(),
                "SESSION_SECURE_COOKIE": "false",
            }
        )
    )


async def test_ping_returns_ok() -> None:
    async with TestClient(_testing_options()) as client:
        resp = await client.get("/api/ping")
        resp.assert_ok().assert_json({"status": "ok", "framework": "karu"})


async def test_home_renders_welcome_inertia_page() -> None:
    async with TestClient(_testing_options()) as client:
        resp = await client.get("/")
        resp.assert_ok()
        page = resp.assert_inertia("Welcome").where("app_name", "{{app_name}}")
        page.where("auth", {"user": None})


async def test_form_post_needs_csrf_and_flashes() -> None:
    async with TestClient(_testing_options()) as client:
        rejected = await client.post("/greet")  # no CSRF token
        assert rejected.status_code in (403, 419)
        (await client.get("/")).assert_ok()
        # Like Inertia's axios client: echo the XSRF-TOKEN cookie back as a header.
        token = client.cookies["XSRF-TOKEN"]
        posted = await client.post("/greet", headers={"X-XSRF-TOKEN": token})
        posted.assert_status(303)
        after = await client.get("/")
        after.assert_inertia("Welcome").flash("status", "Hello from Karu!")


async def test_unknown_page_renders_the_error_component() -> None:
    async with TestClient(_testing_options()) as client:
        missing = await client.get("/does-not-exist")
        missing.assert_status(404)
        missing.assert_inertia("Error").where("status", 404)
