# Karu Starter Application

Minimal Phase 1 starter application powered by the pure ASGI 3.0 Karu HTTP kernel.

## Running Locally

```bash
uv run python starter/main.py serve
```

## Useful Commands

```bash
uv run python starter/main.py list
uv run python starter/main.py route:list
uv run python starter/main.py info
uv run karu key:generate --show
```

## Endpoints

- `GET /` — Welcome HTML page (`home`)
- `GET /api/ping` — JSON health payload (`api.ping`)
- `GET /up` — Built-in health check

## Authentication wiring

`Options(users=auth.user_provider())` is the single user-provider declaration: WebSocket auth uses it and `Authenticate()` derives its `SessionGuard` from it (`r.app.session_guard` in handlers). Sessions follow `SESSION_DRIVER` (`StartSession()` resolves the store); set `SESSION_DRIVER=database` to use the `sessions` table this starter migrates.
