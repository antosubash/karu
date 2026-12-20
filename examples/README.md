# Karu sample apps

Five self-contained sample applications under `examples/`, each built to exercise Karu's distributed and real-time features while covering as much of the core surface as possible. Each app is also a framework probe: bugs and developer-experience gaps are recorded in its `FINDINGS.md`. This page lists the apps, how to run their suites, and which `karu` modules each app touches.

## Apps

| App | Purpose |
|---|---|
| [Auction House](auction/) (`auction`) | Real-time bidding under contention |
| [Render Farm](renderfarm/) (`renderfarm`) | Distributed job pipeline |
| [Kanban Live](kanban/) (`kanban`) | Collaborative board |
| [Pulse](pulse/) (`pulse`) | Metrics ingest and alerting hub |
| [Relay](relay/) (`relay`) | Multi-node chat and notification gateway |

Per-app setup, process layout and findings live in each folder's `README.md` and `FINDINGS.md`.

## Running the tests

Two services are needed for the integration tier:

- **Redis** at `127.0.0.1:6379`, one logical DB per app: `auction` 1, `renderfarm` 2, `kanban` 3, `pulse` 4, `relay` 5.
- **Postgres** at `127.0.0.1:5432` (trust auth, user `postgres`), with databases `auction`, `renderfarm`, `kanban`, `pulse` and `relay`.

From the repository root:

```bash
# Full suite for one app (in-process + integration; needs Redis and Postgres)
uv run pytest examples/<name>/tests

# Tier that needs no services
uv run pytest examples/<name>/tests -m "not integration"
```

The in-process tier uses `karu.testing` fakes and an in-memory SQLite database. Integration tests spawn real processes against Redis and Postgres and skip cleanly when a service is unreachable.

## Coverage matrix

Which `karu` modules each app uses. A cell is ✓ when that app's package (`examples/<name>/<name>/`) or its tests (`examples/<name>/tests/`) import or use the module. Detection is by grep over those two trees for:

- `from karu.<mod>` and `import karu.<mod>` (word boundary after `<mod>`),
- `karu.<mod>.` (attribute access),
- `from karu import <name>`, where `<name>` is the module itself or a name re-exported from it in `packages/karu/src/karu/__init__.py` (for example `once_for` maps to `once`, `App` to `app`).

The last form is needed because the framework's own style is `from karu import date, db, model`. Counting only the first three patterns would leave `model`, `db`, `date` and others unmarked in every app that uses them. Private modules (`_*`) and `docs` / `py.typed` are excluded.

| Module | [Auction House](auction/) | [Render Farm](renderfarm/) | [Kanban Live](kanban/) | [Pulse](pulse/) | [Relay](relay/) | Apps |
|---|---|---|---|---|---|---|
| `karu.app` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.auth` | ✓ |  | ✓ | ✓ | ✓ | 4 |
| `karu.background` |  |  |  |  |  | 0 |
| `karu.cache` | ✓ |  |  |  |  | 1 |
| `karu.cli` |  |  |  |  |  | 0 |
| `karu.config` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.console` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.cookie` |  |  | ✓ |  |  | 1 |
| `karu.crypt` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.date` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.db` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.event` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.factory` | ✓ | ✓ | ✓ | ✓ |  | 4 |
| `karu.finish` |  | ✓ |  |  |  | 1 |
| `karu.hash` | ✓ |  |  |  |  | 1 |
| `karu.head` |  |  | ✓ |  |  | 1 |
| `karu.httpclient` |  |  |  | ✓ |  | 1 |
| `karu.inertia` |  |  | ✓ |  |  | 1 |
| `karu.inspiring` |  |  |  |  | ✓ | 1 |
| `karu.log` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.lottery` |  |  |  | ✓ |  | 1 |
| `karu.mail` | ✓ |  | ✓ |  | ✓ | 3 |
| `karu.middleware` |  | ✓ | ✓ | ✓ | ✓ | 4 |
| `karu.migrate` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.model` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.number` | ✓ |  |  | ✓ |  | 2 |
| `karu.numeric` |  |  |  | ✓ |  | 1 |
| `karu.once` |  |  |  | ✓ |  | 1 |
| `karu.options` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.package` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.pagination` |  |  |  |  |  | 0 |
| `karu.process` |  | ✓ |  |  |  | 1 |
| `karu.queue` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.rate` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.redis` |  |  | ✓ |  |  | 1 |
| `karu.reverb` | ✓ |  | ✓ |  | ✓ | 3 |
| `karu.routing` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.runner` |  |  |  |  |  | 0 |
| `karu.scaffold` |  |  |  |  |  | 0 |
| `karu.schedule` | ✓ |  |  | ✓ | ✓ | 3 |
| `karu.schema` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.seed` | ✓ | ✓ | ✓ | ✓ |  | 4 |
| `karu.session` |  |  | ✓ |  |  | 1 |
| `karu.storage` |  | ✓ |  |  |  | 1 |
| `karu.str` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.task` | ✓ | ✓ |  | ✓ | ✓ | 4 |
| `karu.testing` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.urls` |  |  |  |  |  | 0 |
| `karu.validation` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |
| `karu.view` |  |  | ✓ |  |  | 1 |
| `karu.vite` |  |  | ✓ |  |  | 1 |
| `karu.web` | ✓ | ✓ | ✓ | ✓ | ✓ | 5 |

### Modules not imported directly

The matrix counts **imports**, so modules reached through other APIs show as 0. Three of the
zero rows are in fact exercised indirectly (checked with grep):

| Module | Reached through | Apps |
|---|---|---|
| `karu.pagination` | `query.paginate()` / `cursor_paginate()` | all 5 |
| `karu.urls` | `temporary_signed_route()` / `ValidateSignature` | Render Farm, Kanban, Pulse, Relay |
| `karu.background` | `r.background()` / `client.wait_background()` | Render Farm, Relay |
| `karu.runner` | `karu.run()` in every `main.py` | all 5 |

Not exercised by any app: `karu.cli` (the standalone `karu` CLI) and `karu.scaffold`
(`karu new` / `make:*` generators). Neither is relevant to running an app.

The matrix counts all three forms above. Using only the first two bullets (`from karu.<mod>` / `import karu.<mod>` and `karu.<mod>.`), the per-app cell totals would be: auction 22, renderfarm 19, kanban 23, pulse 23, relay 20 (of 52 modules), against auction 30, renderfarm 27, kanban 28, pulse 31, relay 27 with the import-name form.
