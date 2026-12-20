# Kanban Live

Collaborative kanban boards on Karu: WebSocket presence, HTTP→WebSocket broadcasts that skip the
sender, optimistic concurrency (`version` → `409`), Redis sessions/cache shared by several nodes.

## Run

```bash
cd examples/kanban
cp .env.example .env     # then: uv run --project ../.. karu key:generate --show  → paste into APP_KEY
uv run --project ../.. python main.py migrate
uv run --project ../.. python main.py db:seed            # alice@example.com / password
uv run --project ../.. python main.py serve --port 8301
```

Two nodes (shared Redis + Postgres; identical `APP_KEY`):

```bash
export APP_KEY=... DB_URL=postgresql://postgres@127.0.0.1:5432/kanban \
  REDIS_URL=redis://127.0.0.1:6379/3 SESSION_DRIVER=redis CACHE_DRIVER=redis CACHE_PREFIX=kanban_cache
KANBAN_NODE=A uv run --project ../.. python main.py serve --port 8301 &
KANBAN_NODE=B uv run --project ../.. python main.py serve --port 8302 &
```
Log in on `:8301`, then reuse the cookie on `:8302`. WebSocket events stay node-local (FINDINGS F1).

## Layout
`kanban/bootstrap.py` explicit wiring · `routes.py` named routes/groups/stacks · `handlers/` ·
`models/` (belongsTo, hasMany, many-to-many `board_user`, morph comments + activity, soft-deleted
cards) · `realtime.py` hub + WS endpoint (`/ws/boards/{id}`) · `events.py` listeners ·
`caching.py` (`flexible`, `memo`) · `mail.py` (signed invites) · `resources/views` (Jinja + Inertia
root) · `public/build/manifest.json` (Vite fixture).

## Tests
```bash
uv run pytest examples/kanban/tests                      # unit + live-socket + 2-node integration
uv run pytest examples/kanban/tests -m "not integration" # in-process only
```
Integration tests spawn nodes on 8301/8302 against Redis DB 3 / Postgres `kanban`; they skip when
those are unreachable and always terminate the processes.
