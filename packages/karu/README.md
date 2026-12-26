# Karu (கரு)

> [!WARNING]
> **Experimental project:** Karu is an active experiment exploring a full-stack web framework architecture in Python. APIs and internals may change without notice, and it is **not** intended for production use.

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first Python 3.12+ web framework.

Karu pairs a cohesive, zero-global-state application spine with best-in-class Python engines so you get a unified full-stack developer experience without reinventing battle-tested infrastructure.

## Installation

```bash
uv add "karu[sqlite]"
# or with pip:
pip install "karu[sqlite]"
```

Optional extras:

| Extra | Enables |
| --- | --- |
| `karu[sqlite]` | SQLite async DB, schema, migrations, models (`sqlalchemy`, `alembic`, `aiosqlite`) |
| `karu[postgres]` | PostgreSQL async DB, replicas, partial indexes (`sqlalchemy`, `alembic`, `psycopg[binary]`) |
| `karu[redis]` | `karu.redis`, cache/session stores, Redis queue & broadcast (`redis`) |
| `karu[storage]` | S3-compatible object storage (`obstore`) |
| `karu[mail]` | SMTP mail transport (`aiosmtplib`) |
| `karu[webhooks]` | Standard Webhooks signing & verification (`standardwebhooks`) |
| `karu[schedule]` | Cron schedule expressions (`croniter`) |
| `karu[bcrypt]` | bcrypt password hashing driver (`bcrypt`) |
| `karu[push]` | Push notifications in browsers and installed apps (`http-ece`, `joserfc`) |
| `karu[social]` | Social login with Google, GitHub and Microsoft (`authlib`, `joserfc`) |
| `karu[i18n]` | Translations in `.po` files (`babel`) |
| `karu[testing]` | Faker helpers in `karu.factory` (`faker`) |
| `karu[ai]` | `karu.ai` agents and chat on Pydantic AI (`pydantic-ai-slim`) |
| `karu[otel]` | OpenTelemetry exporter dependencies |

## Quickstart

Scaffold a new Karu app (full-stack Inertia v3 + React + Vite + Tailwind, or add `--api` / `--jinja` for pure Python, and `--auth` for sign-up and login pages):

```bash
uvx karu new my-app
cd my-app
uv sync
pnpm install && pnpm run build   # skip for --api / --jinja
uv run python main.py migrate
uv run python main.py serve
uv run pytest
```

Or build a minimal API directly:

```python
import karu
from karu import App, Options, Routes
from karu.routing import Router
from karu.web import Request, Response, json_response


def api_routes(r: Router) -> None:
    async def hello(req: Request) -> Response:
        return json_response({"message": "hello", "path": req.path})

    r.get("/hello", hello).name("hello")


options = Options(routes=Routes(api=api_routes, api_prefix="/api", health="/up"))
app = App(options)

if __name__ == "__main__":
    karu.run(options)
```

## Core Principles

- **Zero global state & no hidden singletons** — Each HTTP request, queued job, console command, scheduled task, and test client runs inside an isolated `ContextVar`-backed `UnitScope`.
- **Explicit wiring & fail-fast boot** — `Options` declares routes, middleware, drivers, migrations, seeders, commands, schedule, listeners, jobs, ticks, packages, and services. `App(options)` collects all configuration errors at startup into a single `StartupError`.
- **Strict hybrid ecosystem boundary** — Pure ASGI 3.0 `Kernel` and custom `Router` over bounded engines (Starlette stateless primitives only, SQLAlchemy Core + local Alembic `Operations`, Pydantic v2, sync Jinja2, `httpx2`, `cryptography`, `argon2-cffi`, per-`App` `structlog`, `obstore`, `click`, `rich`).
- **Bundled version-matched docs** — Inspect guides programmatically via `karu.docs.list_docs()` and `karu.docs.read_doc("documentation.md")`.

## Links

- [Repository](https://github.com/antosubash/karu)
- [Documentation](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/documentation.md)
- [Changelog](https://github.com/antosubash/karu/blob/main/CHANGELOG.md)
- [Issue Tracker](https://github.com/antosubash/karu/issues)

## License

MIT — see [LICENSE](https://github.com/antosubash/karu/blob/main/LICENSE).
