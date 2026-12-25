"""Shared template snippets for Karu scaffolds (pyproject, .env, registries, test setup)."""

from __future__ import annotations

__all__ = [
    "DB_CHOICES",
    "GITIGNORE",
    "MAIN_PY",
    "MIGRATIONS_INIT",
    "TESTS_CONFTEST",
    "agents_tokens",
    "env_file_content",
    "karu_extras",
    "render_pyproject",
]

DB_CHOICES = ("sqlite", "postgres")

_DEV_DEPENDENCIES = (
    "karu[testing]",
    "pytest>=8",
    "pytest-asyncio>=0.24",
    "ruff>=0.8",
    "ty>=0.0.29",
)

_LINT_RULES = """\
[tool.ruff.lint]
select = [
    "E", "W", "F", "I", "B", "UP", "S", "SIM", "RUF",  # errors, bugs, security, modern Python
    "ANN",  # every function says what it takes and returns
    "ASYNC",  # nothing blocks the event loop
    "N",  # Python's naming rules
    "TID251",  # the calls banned below
]

[tool.ruff.lint.flake8-tidy-imports.banned-api]
"datetime.datetime.now".msg = "Use karu.dates.now(), which tests can control."
"datetime.datetime.today".msg = "Use karu.dates.now(), which tests can control."
"datetime.datetime.utcnow".msg = "Use karu.dates.now(), which tests can control."
"datetime.date.today".msg = "Use karu.dates.today(), which tests can control."
"os.environ".msg = "Read settings from Env, in Services.build or a package's register()."
"os.getenv".msg = "Read settings from Env, in Services.build or a package's register()."
"dotenv.load_dotenv".msg = "Karu reads .env itself."
"alembic.op".msg = "Change tables with karu.schema in a migration."
"sqlalchemy.ext.asyncio.create_async_engine".msg = "Open sessions with karu.db.session()."
"sqlalchemy.ext.asyncio.async_sessionmaker".msg = "Open sessions with karu.db.session()."
"starlette.middleware".msg = "Write middleware as a class with handle(request, next)."
"""

GITIGNORE = (
    ".env\n"
    "__pycache__/\n"
    "*.pyc\n"
    ".pytest_cache/\n"
    ".ruff_cache/\n"
    ".venv/\n"
    "storage/*.db*\n"
    "storage/cache/\n"
    "storage/logs/\n"
    "storage/sessions/\n"
)

MAIN_PY = (
    '"""Command line entrypoint for {{app_name}}."""\n\n'
    "from __future__ import annotations\n\n"
    "import karu\n\n"
    "from app.bootstrap import create_options\n\n"
    'if __name__ == "__main__":\n'
    "    raise SystemExit(karu.run(create_options()))\n"
)

MIGRATIONS_INIT = (
    '"""Database migrations, applied in order by `python main.py migrate`.\n\n'
    "`python main.py make:migration <name>` adds new migrations to this tuple.\n"
    '"""\n\n'
    "from __future__ import annotations\n\n"
    "from karu.migrate import Migration\n\n"
    "MIGRATIONS: tuple[Migration, ...] = ()\n\n"
    '__all__ = ["MIGRATIONS"]\n'
)


TESTS_CONFTEST = (
    '"""Shared test setup for {{app_name}}: every test builds its own application."""\n\n'
    "from __future__ import annotations\n\n"
    "from collections.abc import AsyncGenerator\n\n"
    "import pytest\n"
    "from karu.config import read_testing_env\n"
    "from karu.crypt import generate_key\n"
    "from karu.testing import TestClient\n\n"
    "from app.bootstrap import APP_ROOT, create_options\n\n\n"
    "@pytest.fixture\n"
    "async def client() -> AsyncGenerator[TestClient]:\n"
    '    """A client for the real application, configured for testing."""\n'
    '    values = {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}\n'
    "    env = read_testing_env(values, root=APP_ROOT)\n"
    "    async with TestClient(create_options(env)) as test_client:\n"
    "        yield test_client\n"
)


# What AGENTS.md says about each kind of app: summary, frontend files, frontend commands.
_AGENTS_TEXT = {
    "react": (
        "A full-stack Karu application with an Inertia, React, TypeScript and Tailwind frontend.",
        "- `resources/js/pages/`: Inertia React pages.\n",
        "- Check and build the frontend: `pnpm run types:check` and `pnpm run build`\n",
    ),
    "ssr": (
        "A Karu application that renders its pages on the server with Jinja2 templates.",
        "- `resources/views/`: page templates and their layout. `public/` has the static files.\n",
        "",
    ),
    "api": ("A headless JSON API built with Karu.", "", ""),
}


def agents_tokens(kind: str) -> dict[str, str]:
    """The parts of ``AGENTS.md`` that differ between the kinds of app."""
    summary, files, commands = _AGENTS_TEXT[kind]
    return {
        "{{agents_summary}}": summary,
        "{{agents_frontend_files}}\n": files,
        "{{agents_frontend_commands}}\n": commands,
    }


def karu_extras(db: str, *, redis: bool) -> tuple[str, ...]:
    """The ``karu[...]`` extras for the selected database driver and services."""
    if db not in DB_CHOICES:
        raise ValueError(f"Unsupported --db {db!r}; choose one of: {', '.join(DB_CHOICES)}.")
    return (db, "redis") if redis else (db,)


def render_pyproject(description: str, *, extras: tuple[str, ...], sources: str) -> str:
    """Render a standalone ``pyproject.toml`` (deps, uv source, pytest/ruff/ty config)."""
    dev = ", ".join(f'"{dep}"' for dep in _DEV_DEPENDENCIES)
    return (
        "[project]\n"
        'name = "{{app_slug}}"\n'
        'version = "0.1.0"\n'
        f'description = "{description}"\n'
        'requires-python = ">=3.12"\n'
        f'dependencies = ["karu[{",".join(extras)}]"]\n'
        "\n"
        "[dependency-groups]\n"
        f"dev = [{dev}]\n"
        "\n"
        "[tool.uv]\n"
        "package = false\n"
        "\n"
        f"{sources}"
        "[tool.pytest.ini_options]\n"
        'asyncio_mode = "auto"\n'
        'asyncio_default_fixture_loop_scope = "function"\n'
        'testpaths = ["tests"]\n'
        'pythonpath = ["."]\n'
        "\n"
        "[tool.ruff]\n"
        "line-length = 100\n"
        'target-version = "py312"\n'
        "\n"
        f"{_LINT_RULES}"
        "\n"
        "[tool.ruff.lint.per-file-ignores]\n"
        '"tests/**/*.py" = ["S101", "S105", "S106"]\n'
        "\n"
        "[tool.ruff.lint.isort]\n"
        'known-first-party = ["app"]\n'
        "\n"
        "# Resolve `app` / `tests` from this project, even inside another workspace.\n"
        "[tool.ty.environment]\n"
        'root = ["."]\n'
    )


def env_file_content(app_name: str, key: str, *, db: str, redis: bool) -> str:
    """The generated (secret) ``.env``: local defaults plus the selected services."""
    slug = app_name.lower().replace("-", "_")
    lines = [
        f"APP_NAME={app_name}",
        "APP_ENV=local",
        "APP_DEBUG=true",
        "APP_URL=http://localhost:8000",
        f"APP_KEY={key}",
        "SESSION_SECURE_COOKIE=false",
    ]
    if db == "postgres":
        lines.append(f"DB_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:5432/{slug}")
    if redis:
        lines.append("REDIS_URL=redis://127.0.0.1:6379/0")
    return "\n".join(lines) + "\n"
