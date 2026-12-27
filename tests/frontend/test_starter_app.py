"""Tests for the incremental Phase 1, Phase 2a, and Phase 2b starter application."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from app.bootstrap import create_options
from app.database.factories import NoteFactory
from app.database.seeders.note_seeder import NoteSeeder
from app.models import User
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient


async def test_starter_routes_models_factories_and_seeders(tmp_path: Path) -> None:
    db_file = tmp_path / "starter.db"
    opts = replace(
        create_options(
            env=read_testing_env(
                {
                    "APP_KEY": generate_key(),
                    "DB_URL": f"sqlite+aiosqlite:///{db_file}",
                    "SESSION_SECURE_COOKIE": "false",
                }
            )
        ),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="Karu Starter")),
    )
    async with TestClient(opts) as client:
        mig_res = await client.command().run("migrate")
        assert mig_res.exit_code == 0
        assert "m20260101000000_create_notes" in mig_res.output

        (
            (await client.get("/"))
            .assert_ok()
            .assert_inertia("Welcome")
            .where("app_name", "Karu Starter")
            .where("app_env", "testing")
        )
        (await client.get("/api/ping")).assert_ok().assert_json(
            {"status": "ok", "framework": "karu"}
        )
        (await client.get("/up")).assert_ok().assert_see("ok")

        assert client.get_route("home") == "http://localhost/"
        assert client.get_route("api.ping") == "http://localhost/api/ping"

        route_list = await client.command().run("route:list")
        assert route_list.exit_code == 0
        assert "home" in route_list.output
        assert "api.notes.show" in route_list.output

        # Exercise NoteFactory & NoteSeeder directly.
        made = NoteFactory().make(title="Unsaved")
        assert made.id is None and made.title == "Unsaved"
        await NoteSeeder.run(client.app.db)

        for bad_note in (
            [],
            {"title": ""},
            {"title": None},
            {"title": False},
            {"title": 0},
            {"title": "x" * 121},
            {"title": "x", "body": {"a": 1}},
        ):
            (await client.post("/api/notes", json=bad_note)).assert_status(422)
        created = await client.post("/api/notes", json={"title": "Hello", "body": "World"})
        created.assert_status(201)
        created_data = created.json()
        assert created_data["title"] == "Hello"
        assert created_data["body"] == "World"
        note_id = created_data["id"]

        listed = await client.get("/api/notes?page=1&per_page=2")
        listed.assert_ok()
        data = listed.json()
        assert data["total"] == 4
        assert data["per_page"] == 2
        assert data["current_page"] == 1
        assert data["last_page"] == 2
        assert data["has_more_pages"] is True
        assert len(data["items"]) == 2
        assert data["items"][0]["id"] == note_id
        assert data["items"][0]["title"] == "Hello"

        shown = await client.get(f"/api/notes/{note_id}")
        shown.assert_ok()
        assert shown.json()["title"] == "Hello"

        missing = await client.get("/api/notes/999999")
        missing.assert_status(404)


def test_a_users_email_is_stored_in_lower_case() -> None:
    user = User(name="Ada", email="Ada@Example.com", password="x")
    assert user.email == "ada@example.com"
    user.email = "ADA@example.org"
    assert user.email == "ada@example.org"


async def test_starter_auth_register_login_me_csrf_and_logout(tmp_path: Path) -> None:
    db_file = tmp_path / "starter_auth.db"
    opts = replace(
        create_options(
            env=read_testing_env(
                {
                    "APP_KEY": generate_key(),
                    "DB_URL": f"sqlite+aiosqlite:///{db_file}",
                    "SESSION_SECURE_COOKIE": "false",
                }
            )
        ),
        configure=lambda cfg, _: replace(
            cfg,
            app=replace(cfg.app, name="Karu Starter"),
            hashing=replace(cfg.hashing, time_cost=1, memory_cost=16384, parallelism=1),
        ),
    )
    async with TestClient(opts) as client:
        mig_res = await client.command().run("migrate")
        assert mig_res.exit_code == 0
        assert "m20260101000001_create_users" in mig_res.output
        assert "m20260101000002_create_sessions" in mig_res.output

        # Fetch CSRF token bound to session cookie.
        csrf_res = await client.get("/api/auth/csrf")
        csrf_res.assert_ok()
        csrf_token = csrf_res.json()["csrf_token"]

        # Unauthenticated /api/auth/me returns 401.
        (await client.get("/api/auth/me")).assert_status(401)

        # Register without CSRF token is rejected with 419.
        (
            await client.post(
                "/api/auth/register",
                json={"name": "Ada", "email": "ada@example.com", "password": "secret-password-1"},
            )
        ).assert_status(419)

        # Non-object, empty, null, and non-string required fields must return 422 independently.
        valid_reg = {"name": "Ada", "email": "ada@example.com", "password": "secret-password-1"}
        for bad_reg in (
            [],
            {**valid_reg, "name": ""},
            {**valid_reg, "email": None},
            {**valid_reg, "password": False},
            {**valid_reg, "password": ""},
            {**valid_reg, "name": ["Ada"]},
            {**valid_reg, "email": "not-an-email"},
            {**valid_reg, "password": "x"},
            {**valid_reg, "password": "x" * 2000},
        ):
            (
                await client.post(
                    "/api/auth/register",
                    headers={"X-CSRF-TOKEN": csrf_token},
                    json=bad_reg,
                )
            ).assert_status(422)

        # Register with CSRF token succeeds and logs in.
        reg = await client.post(
            "/api/auth/register",
            headers={"X-CSRF-TOKEN": csrf_token},
            json={
                "name": "Ada",
                "email": "ada@example.com",
                "password": "secret-password-1",
                "remember": True,
            },
        )
        reg.assert_status(201)
        assert reg.json()["email"] == "ada@example.com"
        assert "password" not in reg.json()

        # Authenticated /api/auth/me succeeds.
        (await client.get("/api/auth/me")).assert_ok().assert_json(
            {
                "id": reg.json()["id"],
                "name": "Ada",
                "email": "ada@example.com",
                "email_verified_at": None,
                "created_at": reg.json()["created_at"],
                "updated_at": reg.json()["updated_at"],
            }
        )

        # Logging in gave the session a new CSRF token. Logout fails with 419 without it.
        csrf_token = (await client.get("/api/auth/csrf")).json()["csrf_token"]
        (await client.post("/api/auth/logout")).assert_status(419)
        (await client.post("/api/auth/logout", headers={"X-CSRF-TOKEN": csrf_token})).assert_status(
            204
        )
        (await client.get("/api/auth/me")).assert_status(401)

        # After session invalidation, refresh CSRF token and log back in.
        csrf_res2 = await client.get("/api/auth/csrf")
        csrf_token2 = csrf_res2.json()["csrf_token"]
        # Verify JSON null password does not match a literal password.
        literal_none = await client.post(
            "/api/auth/register",
            headers={"X-CSRF-TOKEN": csrf_token2},
            json={"name": "Null Test", "email": "null@example.com", "password": "None-None"},
        )
        literal_none.assert_status(201)
        fresh = (await client.get("/api/auth/csrf")).json()["csrf_token"]
        (await client.post("/api/auth/logout", headers={"X-CSRF-TOKEN": fresh})).assert_status(204)
        csrf_token3 = (await client.get("/api/auth/csrf")).json()["csrf_token"]
        (
            await client.post(
                "/api/auth/login",
                headers={"X-CSRF-TOKEN": csrf_token3},
                json={"email": "null@example.com", "password": None},
            )
        ).assert_status(422)
        (
            await client.post(
                "/api/auth/login",
                headers={"X-CSRF-TOKEN": csrf_token3},
                json={"email": "null@example.com", "password": "None-None"},
            )
        ).assert_ok()
        fresh = (await client.get("/api/auth/csrf")).json()["csrf_token"]
        (await client.post("/api/auth/logout", headers={"X-CSRF-TOKEN": fresh})).assert_status(204)
        csrf_token4 = (await client.get("/api/auth/csrf")).json()["csrf_token"]

        # Non-object login body fails cleanly with 422.
        (
            await client.post("/api/auth/login", headers={"X-CSRF-TOKEN": csrf_token4}, json=[])
        ).assert_status(422)
        login = await client.post(
            "/api/auth/login",
            headers={"X-CSRF-TOKEN": csrf_token4},
            json={"email": "ada@example.com", "password": "secret-password-1"},
        )
        login.assert_ok()
        assert login.json()["email"] == "ada@example.com"
        (await client.get("/api/auth/me")).assert_ok()


async def test_starter_chat_page_streams_saves_and_starts_over(tmp_path: Path) -> None:
    opts = create_options(
        env=read_testing_env(
            {
                "APP_KEY": generate_key(),
                "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'chat.db'}",
                "AI_CONVERSATION_STORE": "database",
                "SESSION_SECURE_COOKIE": "false",
            }
        )
    )
    async with TestClient(opts) as client:
        (await client.command().run("migrate")).assert_success()
        props = (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]
        assert props["configured"] is False
        assert props["messages"] == []
        body = {
            "id": props["chat_id"],
            "trigger": "submit-message",
            "messages": [{"id": "1", "role": "user", "parts": [{"type": "text", "text": "Hi"}]}],
        }
        with client.fake_ai("Hello there") as fake:
            (await client.post("/chat", json=body)).assert_status(419)
            headers = {"X-CSRF-TOKEN": props["csrf_token"]}
            answer = await client.post("/chat", json=body, headers=headers)
            assert '"type":"finish"' in answer.text
            fake.assert_prompted("assistant", "Hi", times=1)
        props = (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]
        assert [m["parts"][0]["text"] for m in props["messages"]] == ["Hi", "Hello there"]
        (await client.post("/conversations", headers=headers)).assert_status(303)
        fresh = (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]
        assert fresh["chat_id"] != props["chat_id"]
        assert fresh["messages"] == []
