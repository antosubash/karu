"""Shared template snippets for Karu scaffolds (pyproject, .env, registries, test setup)."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources.abc import Traversable
from pathlib import Path

__all__ = [
    "DB_CHOICES",
    "GITIGNORE",
    "MAIN_PY",
    "MIGRATIONS_INIT",
    "SKIP_NAMES",
    "TESTS_CONFTEST",
    "agents_tokens",
    "app_kind",
    "env_example_content",
    "env_file_content",
    "karu_extras",
    "readme_services",
    "render_pyproject",
    "walk_files",
]

DB_CHOICES = ("sqlite", "postgres")

SKIP_NAMES = frozenset({"__pycache__", ".DS_Store", ".ruff_cache", ".pytest_cache"})
_SKIP_SUFFIXES = (".pyc", ".pyo")


def walk_files(
    folder: Traversable, prefix: str = "", *, skip: frozenset[str] = SKIP_NAMES
) -> Iterator[tuple[Traversable, str]]:
    """Every template file under ``folder``, with its path from there."""
    for entry in folder.iterdir():
        if entry.name in skip or entry.name.endswith(_SKIP_SUFFIXES):
            continue
        if entry.is_dir():
            yield from walk_files(entry, f"{prefix}{entry.name}/", skip=skip)
        else:
            yield entry, prefix + entry.name


def app_kind(root: Path) -> str:
    """``react``, ``ssr`` or ``api``, told by the pages the app in ``root`` has."""
    resources = root / "resources"
    if (resources / "js" / "pages").is_dir():
        return "react"
    return "ssr" if (resources / "views" / "layouts" / "base.html").is_file() else "api"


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
"starlette.middleware.base.BaseHTTPMiddleware".msg = "Use Karu Middleware or asgi_middleware()."
"""

GITIGNORE = (
    ".env\n"
    ".env.*\n"
    "*.env\n"
    ".envrc\n"
    "!.env.example\n"
    "__pycache__/\n"
    "*.pyc\n"
    ".pytest_cache/\n"
    ".ruff_cache/\n"
    ".venv/\n"
    "storage/*.db*\n"
    "storage/app/\n"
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
    "import dataclasses\n"
    "from collections.abc import AsyncGenerator\n\n"
    "import pytest\n"
    "from karu.config import Config, Env, read_testing_env\n"
    "from karu.crypt import generate_key\n"
    "from karu.testing import TestClient\n\n"
    "from app.bootstrap import APP_ROOT, create_options\n\n\n"
    "@pytest.fixture\n"
    "async def client() -> AsyncGenerator[TestClient]:\n"
    '    """A client for the real application, configured for testing."""\n'
    "    values = {\n"
    '        "APP_KEY": generate_key(),\n'
    '        "SESSION_SECURE_COOKIE": "false",\n'
    "    }\n"
    "    env = read_testing_env(values, root=APP_ROOT)\n"
    "    opts = create_options(env)\n"
    "    prev = opts.configure\n\n"
    "    def _configure(cfg: Config, env_: Env) -> Config:\n"
    "        updated = prev(cfg, env_) if prev is not None else None\n"
    "        base = updated if updated is not None else cfg\n"
    "        # Not UTC, so that a test notices a time that is not converted to local time.\n"
    '        app_cfg = dataclasses.replace(base.app, timezone="Asia/Kolkata")\n'
    "        return dataclasses.replace(base, app=app_cfg)\n\n"
    "    async with TestClient(dataclasses.replace(opts, configure=_configure)) as test_client:\n"
    "        yield test_client\n"
)


# What AGENTS.md says per app kind: summary, routes, frontend files, frontend commands, react skill.
_AGENTS_TEXT = {
    "react": (
        "A full-stack Karu application with an Inertia, React, TypeScript and Tailwind frontend.",
        "`web.py`, `api.py`, `channels.py`",
        "- `resources/js/pages/`: Inertia React pages.\n",
        "- Check and build the frontend: `pnpm run types:check` and `pnpm run build`\n",
        "| Inertia v3, React, Vite, SSR, live props"
        " | `inertia-frontend` | `frontend-and-inertia.md`, `theming.md` |\n",
    ),
    "ssr": (
        "A Karu application that renders its pages on the server with Jinja2 templates.",
        "`web.py`, `channels.py`",
        "- `resources/views/`: page templates and their layout. `public/` has the static files.\n",
        "",
        "",
    ),
    "api": ("A headless JSON API built with Karu.", "`api.py`, `channels.py`", "", "", ""),
}


def agents_tokens(kind: str) -> dict[str, str]:
    """The parts of ``AGENTS.md`` that differ between the kinds of app."""
    summary, routes, files, commands, react_skill = _AGENTS_TEXT[kind]
    return {
        "{{agents_summary}}": summary,
        "{{agents_routes}}": routes,
        "{{agents_frontend_files}}\n": files,
        "{{agents_frontend_commands}}\n": commands,
        "{{agents_react_skill}}\n": react_skill,
    }


def karu_extras(db: str, *, redis: bool) -> tuple[str, ...]:
    """The ``karu[...]`` extras for the selected database driver and services."""
    if db not in DB_CHOICES:
        raise ValueError(f"Unsupported --db {db!r}; choose one of: {', '.join(DB_CHOICES)}.")
    # "schedule": every app has app/commands/schedule.py, so `schedule:list` must work.
    return (db, "schedule", "redis") if redis else (db, "schedule")


def render_pyproject(
    description: str, *, extras: tuple[str, ...], packages: tuple[str, ...] = (), sources: str
) -> str:
    """Render a standalone ``pyproject.toml`` (deps, uv source, pytest/ruff/ty config)."""
    dev_dependencies = list(_DEV_DEPENDENCIES)
    if "sqlite" not in extras:
        # Tests run on in-memory SQLite unless tests/conftest.py names another database.
        dev_dependencies[0] = "karu[sqlite,testing]"
    dev = ", ".join(f'"{dep}"' for dep in dev_dependencies)
    dependencies = ", ".join(f'"{dep}"' for dep in (f"karu[{','.join(extras)}]", *packages))
    return (
        "[project]\n"
        'name = "{{app_slug}}"\n'
        'version = "0.1.0"\n'
        f'description = "{description}"\n'
        'requires-python = ">=3.12"\n'
        f"dependencies = [{dependencies}]\n"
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
        '"app/database/factories/**/*.py" = ["S105", "S106"]\n'
        '"tests/**/*.py" = ["S101", "S105", "S106"]\n'
        "\n"
        "[tool.ruff.lint.isort]\n"
        'known-first-party = ["app"]\n'
        "\n"
        "# Resolve `app` / `tests` from this project, even inside another workspace.\n"
        "[tool.ty.environment]\n"
        'root = ["."]\n'
    )


def _service_settings(slug: str, *, db: str, redis: bool) -> dict[str, str]:
    """The settings that point at the services chosen with ``--db`` and ``--redis``."""
    settings: dict[str, str] = {}
    if db == "postgres":
        settings["DB_URL"] = f"postgresql+psycopg://postgres:postgres@127.0.0.1:5432/{slug}"
    if redis:
        settings["REDIS_URL"] = "redis://127.0.0.1:6379/0"
        # Queued jobs run in another process, which can't see a cache or broadcasts in memory.
        for name in ("QUEUE_DRIVER", "CACHE_DRIVER", "BROADCAST_DRIVER"):
            settings[name] = "redis"
    return settings


def env_example_content(
    example: str, app_name: str, *, db: str, redis: bool, extra: dict[str, str]
) -> str:
    """``.env.example`` with the chosen services set, so a fresh clone knows what it needs."""
    slug = app_name.lower().replace("-", "_")
    settings = {**_service_settings(slug, db=db, redis=redis), **extra}
    if not settings:
        return example
    # Added after the commented defaults, which keep their explanations and warnings.
    lines = "".join(f"{name}={value}\n" for name, value in settings.items())
    return f"{example}\n# What this app was created with\n{lines}"


def readme_services(app_name: str, *, db: str, redis: bool) -> str:
    """The README section about the database, background work and documentation."""
    slug = app_name.lower().replace("-", "_")
    if db == "postgres":
        database = (
            f"Create a PostgreSQL database named `{slug}`, and set the user and password in "
            "`DB_URL` in `.env`.\nTests run on in-memory SQLite. To run them on PostgreSQL, "
            "add `DB_URL` to the values in\n`tests/conftest.py`, naming a database that only "
            "the tests use."
        )
    else:
        database = "The database is the SQLite file `storage/karu.db`. Tests use one in memory."
    queue = (
        "Jobs wait in Redis until `queue:work` runs them, so keep it running next to the server.\n"
        "Redis must be running at `REDIS_URL`; the cache and broadcasts use it too.\n"
        "To run jobs at once instead, inside the request that dispatches them, set\n"
        "`QUEUE_DRIVER=sync`."
        if redis
        else "Jobs run at once, inside the request that dispatches them.\nTo run jobs in a worker, "
        "set `QUEUE_DRIVER=database`, run\n`python main.py make:migration create_queue_tables` "
        "and `migrate`, or create the app with `--redis`."
    )
    return (
        "\n## Database\n\n"
        f"{database}\n\n"
        "## Jobs and scheduled tasks\n\n"
        f"{queue}\n\n"
        "```bash\n"
        "uv run python main.py queue:work      # run queued jobs\n"
        "uv run python main.py schedule:work   # run the tasks in app/commands/schedule.py\n"
        "```\n\n"
        "## Documentation\n\n"
        "The guides are installed with Karu. Search them or print where they are:\n\n"
        "```bash\n"
        'uv run python main.py docs:search "<topic>"\n'
        'uv run python -c "from karu.docs import docs_dir; print(docs_dir())"\n'
        "```\n"
    )


def env_file_content(
    app_name: str, key: str, *, db: str, redis: bool, extra: dict[str, str] | None = None
) -> str:
    """The generated (secret) ``.env``: local defaults plus the selected services."""
    slug = app_name.lower().replace("-", "_")
    lines = [
        "APP_ENV=local",
        "APP_DEBUG=true",
        "APP_URL=http://localhost:8000",
        f"APP_KEY={key}",
        "SESSION_SECURE_COOKIE=false",
    ]
    settings = {**_service_settings(slug, db=db, redis=redis), **(extra or {})}
    if db == "postgres":
        lines.append("# Set the user and password of your PostgreSQL server here.")
    lines += [f"{name}={value}" for name, value in settings.items()]
    return "\n".join(lines) + "\n"
