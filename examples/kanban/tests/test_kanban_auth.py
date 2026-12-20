"""Auth: CSRF, flash + old input, redirect-back, intended URL, throttling, encrypted cookies."""

from __future__ import annotations

from pathlib import Path

from kanban.testing import HTML, PASSWORD, csrf_headers, kanban_client, login, make_user
from karu.session import is_valid_session_id


async def test_post_without_csrf_token_is_rejected(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        res = await client.post("/login", data={"email": "a@b.co", "password": "x"}, headers=HTML)
        res.assert_status(403)
        assert res.headers["x-csrf-error"] == "token-mismatch"


async def test_register_validation_flashes_errors_and_old_input(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        await client.get("/register", headers=HTML)
        res = await client.post(
            "/register",
            data={
                "name": "",
                "email": "not-an-email",
                "password": "short",
                "password_confirmation": "nope",
            },
            headers={**HTML, **csrf_headers(client)},
        )
        res.assert_status(303)
        res.assert_validation_errors(["name", "email", "password"])
        form = await client.get("/register", headers=HTML)
        form.assert_ok().assert_see('value="not-an-email"')
        assert "short" not in form.text  # passwords are never flashed back
        # Flash data is consumed by the first render.
        again = await client.get("/register", headers=HTML)
        again.assert_dont_see('value="not-an-email"')


async def test_register_unique_email_and_success_logs_in(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        await make_user(client, "Taken", "taken@example.com")
        await client.get("/register", headers=HTML)
        dup = await client.post(
            "/register",
            data={
                "name": "X",
                "email": "taken@example.com",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
            },
            headers={**HTML, **csrf_headers(client)},
        )
        dup.assert_status(303).assert_validation_errors(["email"])

        ok = await client.post(
            "/register",
            data={
                "name": "Grace",
                "email": "Grace@Example.com",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
            },
            headers={**HTML, **csrf_headers(client)},
        )
        ok.assert_status(303)
        assert ok.headers["location"] == "/boards"
        (await client.get("/boards", headers=HTML)).assert_ok().assert_inertia("Boards/Index")


async def test_login_redirect_back_intended_and_logout(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        user = await make_user(client)
        guest = await client.get("/boards", headers=HTML)
        guest.assert_redirect()
        assert guest.headers["location"] == "/login"

        bad = await login(client, user.email, "wrong password")
        bad.assert_status(303).assert_validation_errors(["email"])
        page = await client.get("/login", headers=HTML)
        page.assert_see(f'value="{user.email}"').assert_see("do not match")

        good = await login(client, user.email)
        good.assert_redirect()
        assert good.headers["location"].endswith("/boards")

        out = await client.post("/logout", headers={**HTML, **csrf_headers(client)})
        out.assert_status(303)
        (await client.get("/boards", headers=HTML)).assert_redirect()


async def test_session_cookie_is_encrypted_and_login_is_throttled(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        user = await make_user(client)
        await login(client, user.email)
        raw = client.cookies["karu_session"]
        assert not is_valid_session_id(raw)  # ciphertext, not the bare session id

        client.clear_cookies()
        statuses = [(await login(client, user.email, f"bad-{i}")).status_code for i in range(7)]
        assert 429 in statuses
