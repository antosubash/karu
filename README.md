# Karu (கரு)

> [!WARNING]
> **Experimental project:** Karu is an active experiment exploring a full-stack web framework architecture in Python. APIs and internals may change without notice, and it is **not** intended for production use.

**Karu** *(Tamil: கரு — "core, kernel, essence")* is a full-stack, async-first web framework for Python 3.12+, inspired by [Laravel](https://github.com/laravel/go-framework).

Karu owns the parts that hold an app together: the app itself, routing, wiring and the scope of each request or job. For the rest it builds on established Python packages, such as Pydantic, SQLAlchemy Core, Starlette's request primitives, Jinja2 and Click.

```python
import karu
from karu import Options, Routes
from karu.routing import Router
from karu.web import Request, Response, json_response
from pydantic import BaseModel


class Greeting(BaseModel):
    name: str


async def greet(request: Request) -> Response:
    form = await request.validate(Greeting)
    return json_response({"message": f"Hello, {form.name}!"})


def api_routes(r: Router) -> None:
    r.post("/greetings", greet).name("greetings.store")


options = Options(routes=Routes(api=api_routes, api_prefix="/api"))

if __name__ == "__main__":
    karu.run(options)
```

Save it as `main.py`, and `APP_ENV=local python main.py serve` starts it on port 8000. Without `APP_ENV`, Karu takes it to be in production and asks for an `APP_KEY`.

## What's Included

| Area | Features |
| --- | --- |
| **HTTP** | Routing, middleware, signed URLs, server-sent events, WebSockets, OpenAPI 3.1 |
| **Data** | Query builder, migrations and SQLAlchemy models for SQLite and PostgreSQL, factories, seeders, pagination, search |
| **Security** | Pydantic v2 validation, sessions, login, password reset, social login, rate limiting, encryption |
| **Frontend** | Inertia v3 with React, Vite and Tailwind, live props, server-side rendering, Jinja2 templates |
| **Background work** | Queues, events, scheduling, durable workflows |
| **Communication** | Mail, notifications, broadcasting over Karu's own WebSocket server |
| **AI** | Pydantic AI agents, streamed chat, saved conversations |
| **Everything else** | Cache, file storage, feature flags, localization with gettext, HTTP client, logs, metrics, tracing |
| **Testing** | Test client, fakes for the subsystems, contract tests for custom drivers |

Everything runs on one machine with Python and SQLite or PostgreSQL. Redis, S3-compatible storage, SMTP, social login and OpenTelemetry export are optional, and only the AI features need a model, from a provider or on your own machine.

## Quickstart

You need [uv](https://docs.astral.sh/uv/), and [pnpm](https://pnpm.io/) for the React frontend:

```bash
uvx karu new my-app
cd my-app
uv sync
pnpm install && pnpm run build   # skip with --api or --jinja
uv run python main.py migrate
uv run python main.py serve      # http://127.0.0.1:8000
```

Run the app's tests with `uv run pytest`, and list its commands with `uv run python main.py list`. To try `main` instead of the latest release, clone this repository and run `uv run karu new my-app --dir=..` in it.

Options for `karu new`:

- `--api` creates a JSON API and `--jinja` creates an app with Jinja2 pages. Neither needs Node.
- `--auth` adds sign-up, login, email verification and password reset pages. It works with React and with `--jinja`.
- `--admin` adds the admin panel of [`karu-admin`](packages/karu-admin/README.md) at `/admin`, in every kind of app. Let someone in with `python main.py admin:grant <email>`.
- `--teams` adds teams, invitations and roles from [`karu-teams`](packages/karu-teams/README.md), with pages at `/teams`. It needs `--auth`, and doesn't work with `--api`, because an invitation opens a page.
- `--db=postgres` uses PostgreSQL instead of SQLite, and `--redis` adds Redis.
- `--no-git` skips `git init`, which otherwise runs unless the app is inside a repository already.
- `--karu-source` sets where the app installs Karu from: `pypi`, a path to a Karu checkout, or `git+<url>[@<rev>]`.

## Documentation

The guides ship inside the package, so they match the version you have installed. Search them with `uv run karu docs:search workflow`, or read them from Python with `karu.docs`.

- [Overview, task finder and optional extras](packages/karu/src/karu/docs/documentation.md)
- [Getting started and core concepts](packages/karu/src/karu/docs/getting-started.md)
- [Structure and configuration](packages/karu/src/karu/docs/structure-and-config.md)
- [HTTP and routing](packages/karu/src/karu/docs/http-and-routing.md)
- [Realtime, WebSockets and broadcasting](packages/karu/src/karu/docs/realtime.md)
- [Database and migrations](packages/karu/src/karu/docs/database-and-migrations.md)
- [Models and factories](packages/karu/src/karu/docs/models-and-factories.md)
- [Validation and security](packages/karu/src/karu/docs/validation-and-security.md)
- [Build login](packages/karu/src/karu/docs/authentication.md)
- [Frontend and Inertia](packages/karu/src/karu/docs/frontend-and-inertia.md)
- [Brand and theme](packages/karu/src/karu/docs/theming.md)
- [Make your own theme](packages/karu/src/karu/docs/custom-theme.md)
- [Installable apps](packages/karu/src/karu/docs/pwa.md)
- [Localization](packages/karu/src/karu/docs/localization.md)
- [Queues, events, scheduling and console](packages/karu/src/karu/docs/async-and-operations.md)
- [Durable workflows](packages/karu/src/karu/docs/workflows.md)
- [Storage, HTTP, webhooks, mail, notifications, feature flags and search](packages/karu/src/karu/docs/integrations-and-io.md)
- [AI agents](packages/karu/src/karu/docs/ai.md)
- [Deployment and observability](packages/karu/src/karu/docs/deployment-and-observability.md)
- [CLI, generators, environment and admin reference](packages/karu/src/karu/docs/cli-and-reference.md)
- [Testing](packages/karu/src/karu/docs/testing.md)
- [Admin panel](packages/karu-admin/README.md), a separate package
- [Content & newsletter](packages/karu-content/README.md), a separate package
- [Page builder](packages/karu-pages/README.md), a separate package
- [Teams, roles and permissions](packages/karu-teams/README.md), a separate package

## Design

- **No global state.** Each request, job, command and scheduled task runs in its own scope, so several apps can run side by side and tests can run in parallel.
- **Explicit wiring.** `app/bootstrap.py` lists everything the app runs. Karu never scans folders to find code.
- **All startup problems at once.** Wrong settings and conflicting routes stop the app before it takes a request, in one combined error.
- **Testing is part of each feature.** Tests send requests through the real middleware and routes, and can control the clock.

[`docs/principles.md`](docs/principles.md) explains the principles and where Karu differs from its inspiration. [`docs/implementation-plan.md`](docs/implementation-plan.md) says what is in scope and what isn't.

## Working on Karu

The repository is a uv workspace with the framework in `packages/karu/`, an example app in [`starter/`](starter/README.md) and the tests in `tests/`.

```bash
uv sync --frozen --dev
pnpm --dir starter install --frozen-lockfile && pnpm --dir starter run build
uv run ruff check .
uv run ruff format --check .
uv run ty check packages/karu/src packages/karu-admin packages/karu-content packages/karu-pages packages/karu-teams tests starter
uv run pytest
```

Some tests need PostgreSQL, Redis, S3 or SMTP and are skipped without them. Read [`AGENTS.md`](AGENTS.md) before changing code; [`REVIEW.md`](REVIEW.md) says how pull requests are reviewed.

## License

MIT — see [`LICENSE`](LICENSE).
