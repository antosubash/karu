# Karu Sample Apps — Plan

Five sample applications that stress Karu's **distributed** and **real-time** features while
exercising as much of the **core** surface as possible. Each app is a self-contained
fixture under `examples/<name>/` and doubles as a framework probe: every bug or DX gap
found is written to that app's `FINDINGS.md` with a minimal reproduction.

## Shared infrastructure (local, real services)

| Service  | Address                                   | Notes                               |
| -------- | ----------------------------------------- | ----------------------------------- |
| Redis    | `redis://127.0.0.1:6379/<db>`             | one logical DB per app (below)      |
| Postgres | `postgresql://postgres@127.0.0.1:5432/<db>` | trust auth; one database per app  |

| App          | Package      | Redis DB | Postgres DB  | Ports        | Builder model |
| ------------ | ------------ | -------- | ------------ | ------------ | ------------- |
| Auction House| `auction`    | 1        | `auction`    | 8101–8109    | Sonnet        |
| Render Farm  | `renderfarm` | 2        | `renderfarm` | 8201–8209    | Sonnet        |
| Kanban Live  | `kanban`     | 3        | `kanban`     | 8301–8309    | Sonnet        |
| Pulse        | `pulse`      | 4        | `pulse`      | 8401–8409    | Sonnet        |
| Relay        | `relay`      | 5        | `relay`      | 8501–8509    | Opus          |

Coverage matrix / final verification pass: Haiku.

## The apps

### 1. Auction House (`auction`) — real-time bidding under contention
- **Real-time:** WebSocket route + `karu.reverb` `ChannelHub` (public `auctions`, private
  `auction.{id}` with authorizer, presence channel of watchers); SSE fallback feed.
- **Distributed:** Redis cache **atomic locks** around bids (many concurrent bidders across
  2 uvicorn processes), Postgres transactions + row locking, Redis `rate` limiter per bidder,
  scheduler `on_one_server()` + `without_overlapping()` closing expired auctions (run two
  `schedule:run` processes simultaneously and prove only one closes).
- **Core:** auth (register/login, argon2 hash, throttled attempts), policies (`Ability`),
  validation (Pydantic, `Sometimes[T]`, `Unique`/`Exists`, Precognition), events + listeners,
  queued mail (`MemoryTransport`/fake) on outbid/won, models + relations + factories + seeders,
  migrations, `number`/`str` helpers, `date.now()` + `client.travel()`.

### 2. Render Farm (`renderfarm`) — distributed job pipeline
- **Distributed:** Redis **and** database queue drivers with multiple `queue:work` processes
  (`--concurrency`), chains, batches (`DatabaseBatchStore`, allow_failures), unique jobs,
  `WithoutOverlapping`, `RateLimited` job middleware, retries/backoff, timeouts, failed jobs +
  `queue:failed` / `queue:retry` / `queue:forget` / `queue:flush`, `--isolated` console command.
- **Real-time:** SSE progress stream per render (polling batch status across processes).
- **Core:** `storage` (local + public disk, `/storage`, signed temporary URLs, HTTP `Range`),
  file upload validation, `process` (`pipe` / `pool`), `task` structured concurrency,
  `on_finish` / `background` / `after_response`, console commands, `make:job` conventions.

### 3. Kanban Live (`kanban`) — collaborative board
- **Real-time:** WebSocket presence per board, broadcast card moves from HTTP handlers to all
  connected clients, `exclude` sender, optimistic-concurrency conflict handling.
- **Distributed:** Redis **session store** + Redis cache shared by two server processes
  (log in on node A, act on node B), cache `flexible()` SWR, `memo()`.
- **Core:** Inertia v3 pages (`assert_inertia`), Jinja views, Vite manifest/head + JSON-LD,
  CSRF, cookies (encrypted), sessions + flash + old input, model relations (belongsTo/hasMany/
  many-to-many/morph), soft deletes, pagination, eager loading, factories/seeders, named routes,
  route groups/middleware stacks, signed URLs for invites, mail for invites.

### 4. Pulse (`pulse`) — metrics ingest & alerting hub
- **Real-time:** SSE live dashboard (`event_stream`), `Tick` / `TickRunner` periodic rollups.
- **Distributed:** high-throughput API ingest from concurrent clients into Postgres,
  read/write replica config with sticky writes, Redis rate limiting per API key, Redis queue for
  alert fan-out, `httpclient` webhook delivery to a real receiver process (retries, timeouts,
  `httpclient` fakes in tests), `lottery` sampling, scheduled aggregations.
- **Core:** API middleware stack (stateless JSON errors), token auth, CORS (`HandleCORS`),
  `TrustHosts`, `TrimStrings`/`ConvertEmptyStrings`, `cache` (`remember`, tags-free patterns),
  `pagination` cursor, `numeric`/`number` formatting, `once` / `once_for`, structured logging
  with `log.with_`, error rendering, `query_into`.

### 5. Relay (`relay`) — multi-node chat & notification gateway
- **Distributed + real-time (hardest):** run **2–3 uvicorn nodes**; build an app-level
  `Package` that bridges each node's in-process `ChannelHub` over **Redis pub/sub** so a
  message sent to node A reaches sockets on node C (framework ships only single-node reverb —
  this app probes how far `Package`/`Registrar`/`builder`/lifespan/`Tick` extend to it).
  Presence across nodes (Redis-backed membership with TTL heartbeats), message ordering,
  node death/reconnect, backpressure (slow consumer drop).
- **Core:** `Package` + child packages, `karu.builder`, `services_of`, fail-fast `StartupError`
  for misconfiguration, `crypt` (encrypted message payloads, `Encrypted[T]`), signed webhooks,
  outbound webhooks via Redis queue + `httpclient`, mail notifications (digest via schedule),
  console commands, `inspiring`, auth for channel authorization, contracts from
  `karu.testing.contracts` reused against the bridge.

## Rules for every app
1. Live in `examples/<name>/`: `main.py`, `<package>/bootstrap.py` (explicit wiring),
   `<package>/...`, `.env.example`, `README.md` (how to run each process), `FINDINGS.md`,
   `tests/` (no `__init__.py`; test files prefixed `test_<package>_`).
2. **Do not modify** `packages/karu`, root `tests/`, `starter/`, root `pyproject.toml`,
   `uv.lock`. Framework bugs → work around in the app, record in `FINDINGS.md`
   (symptom, minimal repro, suspected cause file:line, severity).
3. Follow `AGENTS.md` (Python 3.12+, `date.now()`, no `random` for secrets, no bare `assert`
   in app source, modules < ~300 lines, fakes in tests).
4. Two test tiers: (a) in-process tests with `karu.testing` (TestClient, fakes,
   `RefreshDatabase` on SQLite); (b) `@pytest.mark.integration` tests that spawn real processes
   against Redis/Postgres and skip cleanly when the service is unreachable.
5. Must pass: `uv run pytest examples/<name>/tests`, `uv run ruff check examples/<name>`,
   `uv run ruff format --check examples/<name>`.
