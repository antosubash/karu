"""Putting a picture into an article in the content studio, in a real browser."""

from __future__ import annotations

import base64
import socket
from pathlib import Path
from typing import Any

import pytest
from karu_contrib.content import ContentPackage, anyone

from app.database.migrations import MIGRATIONS
from app.models import User
from karu import Options, db
from karu.auth import ModelUsers
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.testing import live_server

pytestmark = pytest.mark.e2e

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


async def test_a_picture_is_uploaded_and_put_into_the_body(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    with socket.socket() as probe:  # the forms post to APP_URL, so it names the server's port
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "APP_URL": f"http://127.0.0.1:{port}",
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'content.db'}",
            "SESSION_SECURE_COOKIE": "false",
            "FILESYSTEM_LOCAL_ROOT": str(tmp_path / "files"),
        }
    )
    options = Options(
        env=env,
        packages=(ContentPackage(can_edit=anyone),),
        users=ModelUsers(User),
        migrations=MIGRATIONS,
    )
    async with live_server(options, port=port) as server:
        await server.app.migrator().run()
        async with server.app.scope(), db.session() as session:
            password = await server.app.hasher.make("secret-pass-123")
            session.add(User(name="Ada", email="ada@example.com", password=password))

        page, console_errors, page_errors = browser_page
        # The app has no icon, which the browser would log as an error.
        await page.route("**/favicon.ico", lambda route: route.fulfill(status=204))
        await page.goto(f"{server.url}/content-studio/login")
        await page.fill("input[name=email]", "ada@example.com")
        await page.fill("input[name=password]", "secret-pass-123")
        await page.click("button[type=submit]")
        await page.wait_for_url(f"{server.url}/content-studio**")
        await page.goto(f"{server.url}/content-studio/entries/new")
        await page.fill("#body_markdown", "Before ")
        await page.click("[data-kc-media-open]")
        await page.set_input_files(
            "#kc-media-file", {"name": "A river.png", "mimeType": "image/png", "buffer": PNG}
        )
        await page.wait_for_selector("dialog[data-kc-media]", state="hidden")
        body = await page.input_value("#body_markdown")
        assert body.startswith("Before ![A river](/pages/_media/"), body

        # The library shows it, and choosing it puts it in once more.
        await page.click("[data-kc-media-open]")
        await page.click(".kc-media-grid button")
        assert (await page.input_value("#body_markdown")).count("![A river]") == 2
        assert console_errors == [] and page_errors == []
