# Karu Starter Application

Full-stack starter application powered by the pure ASGI 3.0 Karu HTTP kernel, Inertia v3 + React + Vite + Tailwind CSS, SQLAlchemy Core migrations and seeders, SQLAlchemy models (`Note`, `User`), and session authentication.

## Running Locally

```bash
cp starter/.env.example starter/.env
uv run karu key:generate --env-file starter/.env
uv run python starter/main.py migrate
uv run python starter/main.py serve
```

## Admin panel

The starter has [`karu-contrib[admin]`](https://github.com/antosubash/karu-contrib/blob/main/docs/admin.md) turned on. Nobody can use it until you set up the first admin:

```bash
uv run python starter/main.py migrate
uv run python starter/main.py admin:setup
```

Open the printed link in your browser to create the first admin account and sign in (or run `uv run python starter/main.py admin:grant ada@example.com` from the terminal). Then `/admin` lists the notes and the users, and can add, change and delete notes.

The starter has no roles, so **everyone you let in** also gets the pages that [look after the running app](https://github.com/antosubash/karu-contrib/blob/main/docs/admin.md#look-after-the-running-app). They can:

- see what needs attention on the first page;
- read failed jobs' arguments and tracebacks, run those jobs again and delete them;
- run scheduled tasks now;
- clear a cache store, which also resets the counters that limit sign-ins;
- read the history of who changed what.

The schedule cleans up history older than a year, once `schedule:work` runs. Workflows and feature flags get pages too once the app has some. Change `can_operate` in `app/bootstrap.py` to narrow all of this. The failed jobs page stays empty with the default `sync` driver. `QUEUE_DRIVER=database` also needs a migration that calls `karu.queue.create_queue_tables`, and `redis` needs `karu[redis]` and a server.

To run the starter without the panel, remove `_admin_panel()`, its use in `packages=` and the `karu_contrib.admin` import from `app/bootstrap.py`, remove `karu-contrib[admin]` from `pyproject.toml`, and delete `tests/feature/test_admin.py`. `uv run ruff check --fix starter` then removes the imports that only the panel used.

## Tests

```bash
uv sync --dev               # at the repository root: installs pytest
cd starter && uv run pytest
```

`tests/test_standards.py` checks the app against the standards in
`.agents/skills/building-modules/SKILL.md`.

## Server-side rendering

Pages render in the browser unless you turn this on. With it, visitors and search engines get
the page's HTML at once, and React then hydrates it.

```bash
pnpm --dir starter run build:ssr                 # the browser assets and build/ssr/ssr.js
pnpm --dir starter run ssr                       # the renderer, on 127.0.0.1:13714; keep it running
```

Set `INERTIA_SSR_ENABLED=true` in `starter/.env` and restart the app. Run `build:ssr` again, and restart
the renderer, after changing a page. If the renderer is down, pages render in the browser.
Code that pages run while rendering must not use `window`, `document` or `localStorage`.

## Useful Commands

```bash
uv run python starter/main.py list
uv run python starter/main.py route:list
uv run python starter/main.py info
uv run python starter/main.py db:seed
uv run karu key:generate --show
```

## Endpoints

- `GET /` — Welcome Inertia page (`home`)
- `GET /notes`, `POST /notes` — Notes Inertia page and form submission (`notes.index`, `notes.store`)
- `POST /locale` — Remember the visitor's language and reload the page (`locale.update`)
- `GET /chat`, `POST /chat`, `POST /conversations` — AI chat page with streamed answers and saved conversations (`chat.*`, `conversations.store`)
- `GET /api/ping` — JSON health payload (`api.ping`)
- `GET /api/notes`, `GET /api/notes/{note}`, `POST /api/notes` — Notes JSON API (`api.notes.*`)
- `GET /api/auth/csrf`, `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/logout` — Session auth JSON API (`api.auth.*`)
- `GET /admin` — Admin panel, with its own sign-in page (`admin.*`)
- `GET /up`, `GET /ready` — Built-in liveness and readiness probes

## Languages

The app is in English and Spanish. The switcher on the welcome page changes the language, and `locales/es/` holds the translations. After changing text, run `uv run python starter/main.py i18n:extract` and translate the new entries; a test fails while any are missing.

## AI Chat

The chat page needs a model. Install a provider and set `AI_MODEL` and its key in `.env`:

```bash
uv add 'pydantic-ai-slim[anthropic]'
```

```dotenv
AI_MODEL=anthropic:claude-sonnet-5-6
ANTHROPIC_API_KEY=...
```

The agent is in `app/agents/assistant.py` and the handlers are in `app/handlers/chat.py`.

## Authentication Wiring

`app/bootstrap.py` wires `Options(users=ModelUsers(User, remember_token_col="remember_token_hash"))` as the single user-provider declaration used by `Authenticate()` (`request.app.session_guard`), WebSocket auth, and `karu-contrib[admin]`. `StartSession()` in `app/routes/api.py` resolves its store from `SESSION_DRIVER` (set `SESSION_DRIVER=database` to use the `sessions` table migrated by `app/database/migrations/`).
