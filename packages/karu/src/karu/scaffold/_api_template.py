"""Pure-Python headless JSON API template files for `karu new --api`."""

from __future__ import annotations

from karu.scaffold._common import GITIGNORE, MAIN_PY, TESTS_CONFTEST

__all__ = ["API_TEMPLATE_FILES"]

API_TEMPLATE_FILES: dict[str, str] = {
    ".env.example": (
        "APP_ENV=local\n"
        "APP_DEBUG=true\n"
        "APP_URL=http://localhost:8000\n"
        "APP_KEY=\n"
        "# SERVER_HOST=127.0.0.1\n"
        "# SERVER_PORT=8000\n"
        "# DB_URL=sqlite+aiosqlite:///storage/karu.db  # default; relative to the app root\n"
        "# TRUSTED_PROXIES=127.0.0.1,::1  # default is (); set explicit proxy IPs/CIDRs\n"
        "# OPENAPI_ENABLED=false  # serves /openapi.json and /docs, to anyone who can reach them\n"
        "# CACHE_DRIVER=memory\n"
        "# QUEUE_DRIVER=sync\n"
        "# SESSION_DRIVER=cookie\n"
        "# SETTINGS_STORE=memory  # memory | database (needs settings_migration())\n"
        "# REDIS_URL=redis://127.0.0.1:6379/0  # requires karu[redis]\n"
        "# S3_FORCE_PATH_STYLE=true  # required for MinIO/RustFS path-style endpoints\n"
        "# MAIL_MAILER=log  # smtp requires karu[mail]\n"
        "# MAIL_HOST=127.0.0.1\n"
        "# MAIL_PORT=587\n"
        "# MAIL_START_TLS=false  # local Mailpit/SMTP catchers (default: true)\n"
        "# Optional extras: karu[sqlite,redis,mail,schedule,testing]\n"
    ),
    ".gitignore": GITIGNORE,
    "README.md": (
        "# {{app_name}}\n\n"
        "Headless JSON API built with Karu (pure Python, no Node/Vite).\n\n"
        "## Quickstart\n\n"
        "```bash\n"
        "uv sync\n"
        "uv run python main.py migrate\n"
        "uv run python main.py serve --reload\n"
        "uv run pytest\n"
        "```\n\n"
        "With `OPENAPI_ENABLED=true`, as in `.env`, the API is described at `/openapi.json` and "
        "`/docs`.\n"
        "`/up` says the server runs; `/ready` also checks its database and Redis.\n\n"
        "## API tokens\n\n"
        "The routes in `_with_token` in `app/routes/api.py` need a token. "
        "Create one and try it:\n\n"
        "```bash\n"
        'uv run python main.py token:create "My laptop" --scope="*"\n'
        'curl -H "Authorization: Bearer <token>" http://localhost:8000/api/current-token\n'
        "```\n\n"
        "`token:list` and `token:revoke <id>` manage them. The guide `validation-and-security.md` "
        "explains\nscopes, and tokens that act for a user.\n"
    ),
    "main.py": MAIN_PY,
    "app/database/migrations/__init__.py": (
        '"""Database migrations, applied in order by `python main.py migrate`.\n\n'
        "`python main.py make:migration <name>` adds new migrations to this tuple.\n"
        '"""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.migrate import Migration\n\n"
        "from app.database.migrations.m20260101000000_create_api_tokens import (\n"
        "    MIGRATION as CREATE_API_TOKENS,\n"
        ")\n\n"
        "MIGRATIONS: tuple[Migration, ...] = (CREATE_API_TOKENS,)\n\n"
        '__all__ = ["MIGRATIONS"]\n'
    ),
    "app/database/migrations/m20260101000000_create_api_tokens.py": (
        '"""Create the table of API tokens."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.auth import create_api_tokens_table\n"
        "from karu.migrate import Migration\n"
        "from karu.schema import Schema\n\n\n"
        "async def up(schema: Schema) -> None:\n"
        '    """Create the api_tokens table."""\n'
        "    await create_api_tokens_table(schema)\n\n\n"
        'MIGRATION = Migration(name="m20260101000000_create_api_tokens", up=up)\n'
    ),
    "app/__init__.py": '"""{{app_name}} headless JSON API package."""\n',
    "app/bootstrap.py": (
        '"""Application wiring for the {{app_name}} headless JSON API."""\n\n'
        "from __future__ import annotations\n\n"
        "from dataclasses import replace\n"
        "from pathlib import Path\n\n"
        "from karu import App, Options, Registrar, Routes\n"
        "from karu.config import Config, Env\n\n"
        "from app.commands import COMMANDS, schedule\n"
        "from app.database.migrations import MIGRATIONS\n"
        "from app.database.seeders import SEEDERS\n"
        "from app.jobs import JOBS\n"
        "from app.listeners import LISTENERS\n"
        "from app.routes import api, channels\n"
        "from app.services import Services\n\n"
        '__all__ = ["APP_ROOT", "create_app", "create_options"]\n\n'
        "APP_ROOT = Path(__file__).resolve().parent.parent\n\n\n"
        "def _configure(cfg: Config, env: Env) -> Config:\n"
        "    del env\n"
        '    return replace(cfg, app=replace(cfg.app, name="{{app_name}}"))\n\n\n'
        "def register(registrar: Registrar) -> None:\n"
        '    """Add shared services and broadcast channels after all packages have registered."""\n'
        "    registrar.services(Services.build(registrar.env))\n"
        "    channels.register(registrar)\n\n\n"
        "def create_options(env: Env | None = None) -> Options:\n"
        '    """Build Karu Options (tests pass a testing ``env``; otherwise APP_ROOT/.env)."""\n'
        "    # Note: global_ enables TrimStrings and ConvertEmptyStrings by default.\n"
        '    # To preserve raw whitespace or "" strings (e.g. webhook payloads),\n'
        "    # pass `middleware=configure_middleware` to Options(...) below:\n"
        "    #\n"
        "    #   from karu.middleware import ConvertEmptyStrings, MiddlewareStacks, TrimStrings\n"
        "    #\n"
        "    #   def configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:\n"
        "    #       del cfg\n"
        "    #       stacks.global_.remove(TrimStrings).remove(ConvertEmptyStrings)\n"
        "    return Options(\n"
        "        env=env,\n"
        "        configure=_configure,\n"
        "        base_path=APP_ROOT,\n"
        '        routes=Routes(web=None, api=api.register, ready="/ready"),\n'
        "        register=register,\n"
        "        migrations=MIGRATIONS,\n"
        "        seeders=SEEDERS,\n"
        "        commands=COMMANDS,\n"
        "        schedule=schedule.register,\n"
        "        listeners=LISTENERS,\n"
        "        jobs=JOBS,\n"
        "    )\n\n\n"
        "def create_app() -> App:\n"
        '    """Build the App for an ASGI server (uvicorn --factory)."""\n'
        "    return App(create_options())\n"
    ),
    "app/routes/api.py": (
        '"""JSON API routes for {{app_name}}, mounted under /api."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.auth import api_token, via\n"
        "from karu.config import Config\n"
        "from karu.rate import Throttle\n"
        "from karu.routing import Router\n\n"
        "from app.handlers import current_tokens, ping\n\n\n"
        "def register(router: Router, cfg: Config) -> None:\n"
        '    """Register JSON API routes."""\n'
        "    del cfg\n"
        '    router.get("/ping", ping.show).name("api.ping")\n'
        "    # The first limit counts wrong tokens too, by network. The second counts each user,\n"
        "    # or each token without a user.\n"
        "    guard = (Throttle(300, 60), via(api_token), Throttle(60, 60))\n"
        "    router.middleware(*guard).group(_with_token)\n\n\n"
        "def _with_token(router: Router) -> None:\n"
        '    """Routes that need an API token. Limit one with RequireTokenScopes(...)."""\n'
        '    router.get("/current-token", current_tokens.show).name("api.current_token.show")\n'
    ),
    "app/handlers/__init__.py": '"""HTTP handlers for {{app_name}}."""\n',
    "app/handlers/current_tokens.py": (
        '"""The API token of the request, for clients to check theirs."""\n\n'
        "from __future__ import annotations\n\n"
        "from datetime import datetime\n"
        "from typing import TypedDict\n\n"
        "from karu.auth import current_token\n"
        "from karu.openapi import openapi\n"
        "from karu.web import Request, Response, UnauthorizedError, json_response\n\n\n"
        "class CurrentTokenPayload(TypedDict):\n"
        '    """Details of the bearer token that signed the request in."""\n\n'
        "    name: str\n"
        "    scopes: list[str]\n"
        "    expires_at: datetime | None\n\n\n"
        "@openapi(response=CurrentTokenPayload)\n"
        "async def show(request: Request) -> Response:\n"
        '    """Return the token\'s name, scopes and expiry."""\n'
        "    del request\n"
        "    token = current_token()\n"
        "    if token is None:\n"
        "        raise UnauthorizedError()\n"
        "    return json_response(\n"
        '        {"name": token.name, "scopes": token.scopes, "expires_at": token.expires_at}\n'
        "    )\n"
    ),
    "app/handlers/ping.py": (
        '"""The ping handler."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import TypedDict\n\n"
        "from karu.openapi import openapi\n"
        "from karu.web import Request, Response, json_response\n\n\n"
        "class PingPayload(TypedDict):\n"
        '    """Basic JSON health response."""\n\n'
        "    status: str\n"
        "    app: str\n\n\n"
        "@openapi(response=PingPayload)\n"
        "async def show(request: Request) -> Response:\n"
        '    """Return a basic JSON health payload."""\n'
        "    del request\n"
        '    return json_response({"status": "ok", "app": "{{app_name}}"})\n'
    ),
    "tests/conftest.py": TESTS_CONFTEST,
    "tests/feature/test_current_tokens.py": (
        '"""Feature tests for signing in with an API token."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.testing import TestClient\n\n\n"
        "async def test_a_token_signs_in_until_it_is_revoked(client: TestClient) -> None:\n"
        "    async with client.refresh_database():\n"
        "        tokens = client.app.api_tokens\n"
        '        created = await tokens.create("Laptop", scopes=["orders:read"])\n'
        '        headers = {"Authorization": f"Bearer {created.plain_text}"}\n'
        '        found = await client.get("/api/current-token", headers=headers)\n'
        '        assert found.assert_ok().json()["scopes"] == ["orders:read"]\n'
        "        await tokens.revoke(created.token.id)\n"
        '        refused = await client.get("/api/current-token", headers=headers)\n'
        "        refused.assert_unauthorized()\n\n\n"
        "async def test_a_request_without_a_token_is_refused(client: TestClient) -> None:\n"
        '    (await client.get("/api/current-token")).assert_unauthorized()\n'
    ),
    "tests/feature/test_ping.py": (
        '"""Feature tests for the {{app_name}} JSON API."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.testing import TestClient\n\n\n"
        "async def test_ping_returns_ok(client: TestClient) -> None:\n"
        '    (await client.get("/up")).assert_ok()\n'
        "    async with client.refresh_database():  # /ready also checks the migrations\n"
        '        (await client.get("/ready")).assert_ok()\n'
        '    ping = await client.get("/api/ping")\n'
        "    ping.assert_ok()\n"
        '    assert ping.json()["status"] == "ok"\n\n\n'
        "async def test_unknown_routes_answer_in_json(client: TestClient) -> None:\n"
        '    html = {"Accept": "text/html"}\n'
        '    missing = await client.get("/api/does-not-exist", headers=html)\n'
        "    missing.assert_status(404)\n"
        '    assert "application/json" in missing.headers.get("content-type", "")\n'
    ),
}
