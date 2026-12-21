"""Pure-Python headless JSON API template files for `karu new --api`."""

from __future__ import annotations

from karu.scaffold._common import MIGRATIONS_INIT

__all__ = ["API_TEMPLATE_FILES"]

API_TEMPLATE_FILES: dict[str, str] = {
    ".env.example": (
        "APP_NAME={{app_name}}\n"
        "APP_ENV=local\n"
        "APP_DEBUG=true\n"
        "APP_URL=http://localhost:8000\n"
        "APP_KEY=\n"
        "# SERVER_HOST=127.0.0.1\n"
        "# SERVER_PORT=8000\n"
        "# DB_URL=sqlite+aiosqlite:///storage/karu.db  # default; relative to the app root\n"
        "# TRUSTED_PROXIES=127.0.0.1,::1  # set explicit proxy IPs/CIDRs or empty in production\n"
        "# LOG_FORMAT=json\n"
        "# LOG_ACCESS_LEVEL=info\n"
        "# CACHE_DRIVER=memory\n"
        "# QUEUE_DRIVER=sync\n"
        "# SESSION_DRIVER=cookie\n"
        "# REDIS_URL=redis://127.0.0.1:6379/0  # requires karu[redis]\n"
        "# S3_FORCE_PATH_STYLE=true  # required for MinIO/RustFS path-style endpoints\n"
        "# MAIL_MAILER=log  # smtp requires karu[mail]\n"
        "# MAIL_HOST=127.0.0.1\n"
        "# MAIL_PORT=587\n"
        "# MAIL_START_TLS=false  # local Mailpit/SMTP catchers (default: true)\n"
        "# MAIL_FROM_ADDRESS=noreply@example.com\n"
        "# MAIL_FROM_NAME={{app_name}}\n"
        "# Optional extras: karu[sqlite,redis,mail,schedule,testing]\n"
    ),
    ".gitignore": (
        ".env\n"
        "__pycache__/\n"
        "*.pyc\n"
        ".pytest_cache/\n"
        ".ruff_cache/\n"
        ".venv/\n"
        "storage/*.db*\n"
        "storage/logs/\n"
    ),
    "README.md": (
        "# {{app_name}}\n\n"
        "Headless JSON API built with Karu (pure Python, no Node/Vite).\n\n"
        "## Quickstart\n\n"
        "```bash\n"
        "uv sync\n"
        "uv run python main.py migrate\n"
        "uv run python main.py serve\n"
        "uv run pytest\n"
        "```\n"
    ),
    "main.py": (
        '"""CLI entrypoint for the {{app_name}} headless Karu API."""\n\n'
        "from __future__ import annotations\n\n"
        "import karu\n\n"
        "from app.bootstrap import create_options\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(karu.run(create_options()))\n"
    ),
    "app/migrations/__init__.py": MIGRATIONS_INIT,
    "app/__init__.py": '"""{{app_name}} headless JSON API package."""\n',
    "app/bootstrap.py": (
        '"""Application wiring for the {{app_name}} headless JSON API."""\n\n'
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n"
        "from karu import Options, Routes\n"
        "from karu.config import Env\n\n"
        "from app.migrations import MIGRATIONS\n"
        "from app.routes import register_api\n\n"
        '__all__ = ["APP_ROOT", "create_options"]\n\n'
        "APP_ROOT = Path(__file__).resolve().parent.parent\n\n\n"
        "def create_options(env: Env | None = None) -> Options:\n"
        '    """Build Karu Options (tests pass a testing ``env``; otherwise APP_ROOT/.env)."""\n'
        "    # Note: global_ enables TrimStrings and ConvertEmptyStrings by default.\n"
        '    # To preserve raw whitespace or "" strings (e.g. webhook payloads),\n'
        "    # pass `middleware=configure_middleware` to Options(...) below:\n"
        "    #\n"
        "    #   from karu.middleware import ConvertEmptyStrings, MiddlewareStacks, TrimStrings\n"
        "    #\n"
        "    #   def configure_middleware(stacks: MiddlewareStacks) -> None:\n"
        "    #       stacks.global_.remove(TrimStrings).remove(ConvertEmptyStrings)\n"
        "    return Options(\n"
        "        env=env,\n"
        "        base_path=APP_ROOT,\n"
        "        routes=Routes(web=None, api=register_api),\n"
        "        migrations=MIGRATIONS,\n"
        "    )\n"
    ),
    "app/routes.py": (
        '"""JSON API route definitions for {{app_name}}."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.config import Config\n"
        "from karu.routing import Router\n"
        "from karu.web import Request, Response\n"
        "from karu.web import json as json_response\n\n"
        '__all__ = ["register_api"]\n\n\n'
        "async def ping(r: Request) -> Response:\n"
        '    """Return a basic JSON health payload."""\n'
        "    del r\n"
        '    return json_response({"status": "ok", "app": "{{app_name}}"})\n\n\n'
        "def register_api(router: Router, cfg: Config) -> None:\n"
        '    """Register routes mounted under /api."""\n'
        "    del cfg\n"
        '    router.get("/ping", ping).name("api.ping")\n'
    ),
    "tests/test_smoke.py": (
        '"""Smoke tests for the {{app_name}} headless JSON API."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.testing import TestClient\n\n"
        "from app.bootstrap import create_options\n\n\n"
        "async def test_api_smoke() -> None:\n"
        "    async with TestClient(create_options()) as client:\n"
        '        (await client.get("/up")).assert_ok()\n'
        '        ping = await client.get("/api/ping")\n'
        "        ping.assert_ok()\n"
        '        assert ping.json()["status"] == "ok"\n'
        "        missing = await client.get(\n"
        '            "/api/does-not-exist", headers={"Accept": "text/html"}\n'
        "        )\n"
        "        missing.assert_status(404)\n"
        '        assert "application/json" in missing.headers.get("content-type", "")\n'
    ),
}
