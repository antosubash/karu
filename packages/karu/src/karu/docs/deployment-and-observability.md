# Deployment and Observability

This guide covers running Karu in production across multiple processes, securing reverse-proxy headers, health probes, structured logging, Prometheus metrics, and OpenTelemetry tracing.

## Production Process Architecture

A full Karu deployment typically runs these processes from the same codebase and `.env`:

| Process | Command | Role |
| --- | --- | --- |
| **Web server (single worker)** | `exec .venv/bin/python main.py serve` | HTTP + WebSockets for small apps |
| **Web server (multi-worker)** | `WEB_CONCURRENCY=4 exec .venv/bin/uvicorn app.bootstrap:create_app --factory ...` | Multi-process HTTP workers |
| **Queue worker** | `exec .venv/bin/python main.py queue:work --queue=high,default` | Runs queued jobs, queued listeners, mail, notifications, workflows |
| **Scheduler** | `exec .venv/bin/python main.py schedule:work` | Dispatches due scheduled tasks every minute |
| **Reverb WebSockets** *(optional)* | `exec .venv/bin/python main.py reverb:start --host=0.0.0.0 --port=8080` | Dedicated WebSocket hub (with `BROADCAST_DRIVER=redis`) |
| **React SSR** *(optional)* | `pnpm run ssr` | Node server-side renderer on `127.0.0.1:13714` (`INERTIA_SSR_ENABLED=true`) |

### Running Multiple Web Workers

`python main.py serve` always runs a single process. For multiple workers, launch Uvicorn against `create_app()` in `app/bootstrap.py` and set `WEB_CONCURRENCY` so Uvicorn and Karu's startup checks agree:

```bash
WEB_CONCURRENCY=4 exec .venv/bin/uvicorn app.bootstrap:create_app --factory \
    --no-proxy-headers --no-access-log \
    --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 30
```

Why each flag matters:

- `--no-proxy-headers` — prevents Uvicorn from trusting arbitrary `X-Forwarded-*` headers; Karu enforces `TRUSTED_PROXIES` fail-closed.
- `--no-access-log` — keeps query-string tokens out of Uvicorn's raw log; Karu writes structured access logs (`LogConfig.access_level`).
- `--timeout-graceful-shutdown 30` — Uvicorn does not read `ServerConfig.shutdown_timeout`; without this flag an open SSE stream can stall shutdown.
- `exec` — replaces the wrapper shell so `SIGTERM`/`SIGINT` reaches Python directly (never wrap long-running workers in `uv run` under a supervisor without `exec`, because `uv` intercepts the signal).

### Required Shared Drivers for Multi-Worker Deployments

When running more than one web worker or separate queue/scheduler processes:

| Setting | Requirement | Why |
| --- | --- | --- |
| `CACHE_DRIVER` | `redis` or `database` (or `failover`) | Rate limits, login throttling, unique/debounced jobs, and `on_one_server()` locks must be shared across processes |
| `SESSION_DRIVER` | `database`, `redis`, or `cookie` | Never use `memory` or local `file` across multiple servers; use `database`/`redis` when logout must revoke copied cookies |
| `QUEUE_DRIVER` | `redis` or `database` | Workers cannot see `sync`/`memory` jobs |
| `BROADCAST_DRIVER` | `redis` (or `null` if unused) | `local` only reaches sockets in its own process; see below |
| `FEATURE_STORE` | `database` | Required if feature flags or admin overrides must agree across processes |
| `WORKFLOW_STORE` | `database` | Default outside tests; requires `workflows_migration()` |

With more than one worker, startup stops when `BROADCAST_DRIVER=local` is set, or when the app registers a channel with `registrar.channel()` and names no driver. An app that does neither starts, and a broadcast or a web socket then raises an error until you set `BROADCAST_DRIVER`. A driver given in `Options(config=...)` counts as set.

Uvicorn starts a worker again when it fails to start, without end. If the log repeats a `StartupError`, stop the server and fix the setting it names.

### Process Signals and Exit Codes

`serve`, `queue:work`, `schedule:work`, and `reverb:start` all handle `SIGTERM` and `SIGINT` gracefully: in-flight requests/jobs/tasks drain, ticks stop, `on_shutdown` hooks run in LIFO order, and the process exits `0`.

| Exit Code | Meaning |
| --- | --- |
| `0` | Success or graceful shutdown on `SIGTERM`/`SIGINT` |
| `1` | Command failure, `StartupError`, or a server that could not start, such as on a port in use |
| `2` | Invalid CLI argument or option |
| `130` | `SIGINT` before startup completed |

### Replacing Instances Without Lost Requests

On `SIGTERM`, Uvicorn stops listening at once. Requests that a proxy sends or has queued for that instance at that moment fail with `502`, and some that were on their way can too, however long `ServerConfig.shutdown_timeout` is. So take an instance out of the load balancer before you stop it:

1. Stop new requests to it, such as with `set server <backend>/<server> state drain` in HAProxy, or a `preStop` hook that sleeps a few seconds in Kubernetes.
2. Wait until the balancer has noticed and the requests in flight have finished.
3. Send `SIGTERM`, start the new version, and put it back once `/ready` answers `200`.

Run `migrate` before the first new instance starts, and replace one instance at a time. Queue workers and the scheduler need no balancer. The scheduler finishes what it runs and exits. A queue worker waits for its jobs for `ServerConfig.shutdown_timeout` (30 seconds, or its `--shutdown-timeout`), then cancels those still running and gives them back to the queue, so allow for your longest job.

## Containers

`karu new` writes a `Dockerfile` and a `.dockerignore`. The image installs the app's dependencies, builds the React assets where the app has any, and runs `serve` as an unprivileged user.

```bash
docker build -t my-app .
docker run --env-file production.env my-app python main.py migrate
docker run --env-file production.env -p 8000:8000 my-app
```

- `.env` and files ending in `.env`, such as `production.env`, are left out of the image. Give the settings as environment variables: at least `APP_KEY`, `APP_URL` and, for an app with a database, `DB_URL`. New apps also keep these files out of git; in an app made before that, add `*.env`, `.env.*`, `.envrc` and `!.env.example` to `.gitignore`. Better still, keep `production.env` outside the app's folder.
- Commit `uv.lock` and `pnpm-lock.yaml`, so that an image has the versions you tested.
- A file written in the container is lost with it. Use PostgreSQL, or mount a volume at `/app/storage` for SQLite and local uploads.
- A package that the app installs from a folder beside it, such as one made by `make:package`, is outside the build folder. Publish it, or build from the parent folder and change the `COPY` lines to match.
- The image has no Node, so it can't run React server-side rendering. Leave `INERTIA_SSR_ENABLED` off, or run the renderer in a container of its own.
- Run `queue:work` and `schedule:work` from the same image, as `docker run ... my-app python main.py queue:work`.

## Multi-Node Deployments (`APP_CLUSTER=true`)

Every Karu feature runs locally on one machine with zero external services and scales across multiple hosts without rewriting application code. Enable `APP_CLUSTER=true` in every process of a multi-node deployment so Karu validates your shared backing services at boot.

### Cluster Process Topology

Run stateless application containers from the same image alongside shared stateful services:

| Role | Process / Service | Scaling & Notes |
| --- | --- | --- |
| **Web nodes** | `python main.py serve` (or multi-worker Uvicorn) | Stateless; scale horizontally behind a load balancer without sticky sessions |
| **Queue workers** | `python main.py queue:work --queue=high,default` | Scale horizontally; workers claim jobs atomically from Redis or PostgreSQL |
| **Scheduler** | `python main.py schedule:work` | Run one instance, or two+ redundant instances with `.on_one_server()` on scheduled tasks |
| **Reverb WebSockets** | `python main.py reverb:start --host=0.0.0.0 --port=8080` | Scale horizontally with `BROADCAST_DRIVER=redis` so broadcasts and presence fan out across nodes |
| **PostgreSQL** | Primary (`DB_URL`) + optional read replicas (`DB_READ_URLS`) | Install `karu[postgres]`; reads route round-robin to replicas with sticky write pinning enabled by default (`DatabaseConfig(sticky=True)`), automatic 30 s cooldown (`replica_cooldown=30.0`), and primary fallback when a replica is unreachable |
| **Redis** | Shared Redis (`REDIS_URL`) | Install `karu[redis]` for shared cache, locks, rate limits, sessions, queues, and broadcast pub/sub |
| **Object storage** | S3-compatible bucket (`FILESYSTEM_DISK=s3`, `STORAGE_PUBLIC_DRIVER=s3`) | Install `karu[storage]` (`obstore`) and set `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and `STORAGE_PUBLIC_URL` |

### Required Cluster Environment Variables & Boot Validation

Setting `APP_CLUSTER=true` turns on strict multi-node startup validation so misconfigured nodes fail fast with `StartupError` before accepting traffic:

| Env Var | Recommended Cluster Value | Rejected by `APP_CLUSTER=true` |
| --- | --- | --- |
| `APP_CLUSTER` | `true` | Enables strict multi-node checks across all processes |
| `DB_URL` | `postgresql+psycopg://...` | SQLite URLs when the app uses a database |
| `REDIS_URL` | `redis://...` | Required by Redis-backed cache, session, queue, or broadcast drivers |
| `CACHE_DRIVER` | `redis` or `database` (or `failover`) | `memory`, `file`, `discard` |
| `SESSION_DRIVER` | `redis`, `database`, or `cookie` | `memory`, `file` |
| `QUEUE_DRIVER` | `redis` or `database` | `memory` |
| `BROADCAST_DRIVER` | `redis` (or `null` if unused) | `local` (when set or when `registrar.channel()` is registered) |
| `SETTINGS_STORE` | `database` (with `settings_migration()`) | `memory` (when runtime settings are registered) |
| `FEATURE_STORE` | `database` (with `features_migration()`) | `memory` (when feature flags are registered) |
| `WORKFLOW_STORE` | `database` (with `workflows_migration()`) | Default outside tests; shared across web and worker nodes |
| `TRUSTED_PROXIES` | Load balancer IPs/CIDRs (e.g. `10.0.0.0/8`) | Empty default is fail-closed; avoid `*` in production |
| `TRUSTED_HEADERS` | Optional allowlist (e.g. `x-forwarded-for,x-forwarded-proto,x-forwarded-host`) | Restricts which forwarded headers are honored from trusted proxies |

When `APP_CLUSTER=true` is enabled while `FILESYSTEM_DISK=local` or `STORAGE_PUBLIC_DRIVER=local` is still active, Karu logs a `cluster.local_storage` startup warning so you remember to switch to S3 (`FILESYSTEM_DISK=s3` / `STORAGE_PUBLIC_DRIVER=s3`) or mount a shared volume.

### Shared-Nothing Runtime Behaviour

- **Cross-node `SettingsManager` invalidation:** `SettingsManager` caches a short per-process TTL snapshot (5 s default) for fast reads and bumps a shared cache version key on `set()` and `reset()`. Peer nodes check that version key and refresh immediately instead of serving stale values until TTL expiry.
- **Scheduled task locking (`on_one_server()`):** Redundant `schedule:work` processes coordinate through shared cache locks (Redis or database) so each due task runs once per slot, and `without_overlapping()` prevents concurrent runs across nodes.
- **Advisory migration locking & zero-downtime rollouts:** On PostgreSQL, `python main.py migrate` acquires a session advisory lock (`pg_try_advisory_lock`) so simultaneous deploy hooks or init containers do not race. Run `migrate` before starting new web/worker containers, then replace nodes one at a time.
- **Liveness (`/up`) vs. readiness (`/ready`):** Point orchestrator liveness probes at `/up` (fast `200 "ok"` before middleware) and traffic readiness probes at `/ready` (opt-in via `Routes(ready="/ready")`, enabled by default in `karu new`; checks PostgreSQL, Redis, and pending migrations, returning `503` on failure or once `app.stop_event` is set).
- **Graceful shutdown:** Remove a web node from the load balancer before sending `SIGTERM` (see [Replacing Instances Without Lost Requests](#replacing-instances-without-lost-requests)). `serve` and `reverb:start` drain within `ServerConfig.shutdown_timeout` (default `30.0` s, or `--timeout-graceful-shutdown` for multi-worker Uvicorn), `queue:work` honours `--shutdown-timeout`, and `schedule:work` stops scheduling new ticks and waits for in-flight runs to finish before running `on_shutdown` hooks in LIFO order and exiting `0`.

### Testing Multi-Node Behaviour (`two_apps`)

Boot two isolated `App`/`TestClient` instances in the same test process with `karu.testing.two_apps` and run the built-in cross-node contracts from `karu.testing.contracts`:

```python
from karu.testing import two_apps
from karu.testing.contracts import (
    contract_cross_node_queue,
    contract_cross_node_schedule,
    contract_cross_node_sessions,
    contract_cross_node_settings,
    contract_cross_node_shared_state,
)


async def test_cluster_contracts(redis_url: str, pg_url: str) -> None:
    env = {
        "APP_CLUSTER": "true",
        "SESSION_DRIVER": "redis",
        "QUEUE_DRIVER": "redis",
        "SETTINGS_STORE": "database",
    }
    async with two_apps(build_options, redis_url=redis_url, db_url=pg_url, env=env) as (a, b):
        await contract_cross_node_shared_state(a, b)
        await contract_cross_node_sessions(a, b)
        await contract_cross_node_settings(a, b, my_setting, "alpha", "beta")
        await contract_cross_node_schedule(a, b)
        await contract_cross_node_queue(a, b)
```

### Reference `docker-compose.yml`

A production-like multi-node stack running stateless web nodes, queue workers, a scheduler, and a Reverb WebSocket server against PostgreSQL and Redis (put `APP_KEY`, `APP_URL`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and a full `http(s)` `STORAGE_PUBLIC_URL` in `production.env`, and enable `Routes(ready="/ready")` on the app):

```yaml
x-app: &app
  image: my-app:latest
  restart: unless-stopped
  env_file:
    - production.env
  environment:
    APP_ENV: production
    APP_CLUSTER: "true"
    DB_URL: postgresql+psycopg://karu:${POSTGRES_PASSWORD}@postgres:5432/karu
    REDIS_URL: redis://redis:6379/0
    CACHE_DRIVER: redis
    SESSION_DRIVER: redis
    QUEUE_DRIVER: redis
    BROADCAST_DRIVER: redis
    SETTINGS_STORE: database
    FEATURE_STORE: database
    WORKFLOW_STORE: database
    FILESYSTEM_DISK: s3
    STORAGE_PUBLIC_DRIVER: s3
    TRUSTED_PROXIES: 10.0.0.0/8,172.16.0.0/12
  depends_on:
    postgres:
      condition: service_healthy
    redis:
      condition: service_healthy

services:
  web:
    <<: *app
    command: ["python", "main.py", "serve", "--host=0.0.0.0", "--port=8000"]
    deploy:
      replicas: 2
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready')"]
      interval: 10s
      timeout: 3s
      retries: 3

  worker:
    <<: *app
    command: ["python", "main.py", "queue:work", "--queue=high,default"]
    deploy:
      replicas: 2

  scheduler:
    <<: *app
    command: ["python", "main.py", "schedule:work"]

  reverb:
    <<: *app
    command: ["python", "main.py", "reverb:start", "--host=0.0.0.0", "--port=8080"]
    ports:
      - "8080:8080"

  postgres:
    image: postgres:17-alpine
    restart: unless-stopped
    environment:
      POSTGRES_USER: karu
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      POSTGRES_DB: karu
    volumes:
      - pg_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U karu -d karu"]
      interval: 5s
      timeout: 3s
      retries: 5

  redis:
    image: redis:7-alpine
    restart: unless-stopped
    command: ["redis-server", "--appendonly", "yes"]
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 5

volumes:
  pg_data:
  redis_data:
```

Run `docker compose run --rm web python main.py migrate` before starting or rolling out new containers.

## Production Security Checklist

1. **Environment and key:**
   - `APP_ENV=production` (the default when unset) and `APP_DEBUG=false`
   - In production, the web server, `reverb:start`, `queue:work`, `schedule:work`, `schedule:run` and your own commands with `with_ticks` don't start without `APP_KEY`. An app with migrations or a database-backed driver also needs `DB_URL`; name `sqlite+aiosqlite:///storage/karu.db` to keep SQLite, on a disk that outlives the container. One-off commands such as `migrate` are not held to this.
   - `APP_URL=https://example.com` (used by `TrustHosts`, signed URLs, and email links). A wrong one answers `400` to every request and logs `http.untrusted_host`, while `/ready` stays `200`.
   - Generate `APP_KEY` via `karu key:generate --show`. To rotate keys without invalidating existing sessions or encrypted columns, move the old key into comma-separated `APP_PREVIOUS_KEYS`.
2. **Reverse proxy headers:**
   - `TRUSTED_PROXIES` defaults to empty `()` (fail-closed). Set it to the exact IP addresses or CIDRs of your reverse proxies (e.g. `TRUSTED_PROXIES=127.0.0.1,10.0.0.0/8`). Avoid `*` in production (logs `security.trusted_proxies_wildcard`).
3. **Cookies and headers:**
   - Keep `SESSION_SECURE_COOKIE=true` (the default) over HTTPS.
   - Enable HSTS and tighten CSP on `SecurityHeaders` once the whole site is on HTTPS (see [Middleware](http-and-routing.md#middleware-karumiddleware)).
4. **Migrations before traffic:**
   - Run `python main.py migrate` before routing traffic to new containers. Karu holds a concurrency lock during migrations so simultaneous deploy hooks do not race.
   - Restart the `queue:work` processes together with the web processes. A queued job that the old workers don't know yet waits up to 10 minutes for a worker with the new code. Restart the workers first when a deploy adds a [workflow](workflows.md), or an argument to a job that they already know.
5. **Startup warnings:**
   - Karu refuses to boot on missing extras or invalid settings, and logs warnings for typos in env var names, empty `APP_KEY` outside production, `SESSION_SECURE_COOKIE=false` outside local/testing, `MAIL_MAILER=log`/`discard` in production, public `/docs` or `/metrics`, and unreachable DB/Redis or pending migrations.

## Health and Readiness Probes

Configure both probes on `Routes`:

```python
from karu import Options, Routes

options = Options(
    routes=Routes(web=web_routes, api=api_routes, health="/up", ready="/ready"),
)
```

- **Liveness (`/up`, enabled by default):** Returns `200 "ok"` before middleware. Set `health=None` to disable.
- **Readiness (`/ready`, opt-in):** Checks DB reachability (`SELECT 1`), Redis (`PING` when configured), and that no migrations are pending. Returns `200 {"status": "ok", "checks": {...}}` when ready, or `503 {"status": "degraded", "checks": {...}}` during failures, without leaking raw internal error messages. On shutdown Uvicorn closes its port first, so the probe then gets no answer. A server that keeps listening while it drains answers `503 {"status": "shutting_down"}` once `app.stop_event` is set. A request still running after `ServerConfig.shutdown_timeout` is cancelled, and `serve` gives it a few seconds to clean up and answers 503. Under the `uvicorn` command, which does not wait, such a request can end in a 500 instead.

## Structured Logging (`karu.log`)

Each `App` owns an isolated `structlog.wrap_logger()` instance — Karu never calls global `structlog.configure()`.

```python
from karu import log

log.with_(tenant_id=42)
log.info("invoice.sent", invoice_id=99, amount_cents=4900)
```

### Configuration

Only `LOG_CHANNEL` and `LOG_LEVEL` are read from the environment; configure `path`, `days`, `format`, and `access_level` on `LogConfig` in `Options.configure(cfg, env)`.

| Setting | Default | Values / Notes |
| --- | --- | --- |
| `LOG_CHANNEL` (`LogConfig.channel`) | `"stderr"` | `"stderr"`, `"daily"`, `"discard"`, `"null"` |
| `LOG_LEVEL` (`LogConfig.level`) | `"INFO"` | `"DEBUG"`, `"INFO"`, `"WARNING"`, `"ERROR"`, `"CRITICAL"` |
| `LogConfig.path` | `"storage/logs/karu.log"` | Used by `"daily"`, which writes `karu-YYYY-MM-DD.log` (UTC date) |
| `LogConfig.days` | `14` | Daily log files to retain (`0` keeps all) |
| `LogConfig.format` | `""` | `"json"` (default everywhere but `local`) or `"console"` (default locally) |
| `LogConfig.access_level` | `""` | Per-request access log level: `"info"` (default), `"debug"`, or `"off"` |

A log that can't be written, for example because the disk is full, never fails the request or job that logs. With `daily` the lines go to stderr then; what can't be written there is lost, so watch the free space of the disk that holds the logs.

### Automatic Secret Scrubbing

Karu automatically redacts values whose key matches or ends with any name in `karu.log.SECRET_KEYS` (such as `password`, `token`, `secret`, `api_key`, `authorization`, `cookie`, `db_password`), inside dicts, dataclasses, Pydantic models, and formatted text (`api_key=x`, `password: x`, JSON strings, query strings, `--password x`).

- Add application-specific sensitive keys with `Options(log_secret_keys=("pin_code", "ssn"))` — these also redact longer suffixes (`user_pin_code`) and debug error pages.
- Pass passphrases with spaces as structured fields (`log.info("auth", passphrase=val)`), never interpolated into a message string.
- What a Pydantic `ValidationError` quotes of the rejected input is redacted. The field, the reason and the type of the input stay.
- A row that a PostgreSQL error quotes (`Failing row contains (...)`) is redacted, and so are the values of `Key (api_token)=(...)` when a column has a secret name.
- Use `log.with_hidden(key=val)` for scope-bound attributes that should not appear on normal log lines.

### Security Events

Karu writes these warnings without any setup:

| Line | When |
| --- | --- |
| `auth.login.failed` | A `SessionGuard` refused a password, in your app, the admin panel or the page builder. `user_id` and `user_type` are there if the account exists. |
| `auth.login.throttled` | `attempt_throttled()` refused to check, because of too many tries. |
| `http.request.throttled` | `Throttle` answered `429`, with its `limit`, and the `user` if someone is signed in. |
| `http.untrusted_host` | `TrustHosts` refused a `Host`, at most once a minute. |
| `websocket.untrusted_origin` | A WebSocket handshake came from an `Origin` that isn't allowed, at most once a minute. |
| `csrf.session_cookie_missing` | A form was refused because no session cookie came with it, at most once a minute. |

The first three have the `client` address, the `route`, `request_id`, `method` and `path`. The last three have what to check and how many were left out since the line before: `http.untrusted_host` has the `host`, `websocket.untrusted_origin` the `origin`, and `csrf.session_cookie_missing` the `cookie_name`. The two lines about a limit are written once per window and key, not for every request. None has the password or the address that was typed, because people type passwords into that field too. Behind a proxy, set `TRUSTED_PROXIES`, or `client` is the proxy.

To be told at once, listen to the [login events](validation-and-security.md), `LoginFailed` and `LoginThrottled`. A listener runs for every refused try, so limit how often it sends, and don't pass on `event.email`:

```python
from karu import current_app
from karu.auth import LoginThrottled
from karu.mail import Email
from karu.package import Registrar


async def alert_on_refused_logins(event: LoginThrottled) -> None:
    app = current_app()
    if app is None or not await app.cache.add("alert:logins", True, ttl=3600):
        return  # sent within the last hour
    await app.mail.queue(
        Email()
        .to("ops@example.com")
        .subject("Logins are being refused")
        .text("Search the log for auth.login.throttled.")
    )


def register(registrar: Registrar) -> None:
    registrar.listen(LoginThrottled, alert_on_refused_logins)
```

For anything else, such as a rise in `401` or `403` answers, set up alerts in the system that collects your log.

### Standard Library `logging` Bridge

When running via `karu.run()` or an ASGI server, Python's `logging` module forwards records into the app logger with a `logger` field unless you configured the root logger beforehand or supplied `Options(logger=...)`. `karu` and `app` follow `LOG_LEVEL`; third-party loggers stay at `WARNING` by default so libraries do not log full URLs at `INFO`.

## Prometheus Metrics (`karu.metrics`)

Opt in via `.env` (`METRICS_ENABLED=true`, optional `METRICS_PATH="/metrics"`, `METRICS_AUTH_TOKEN=...`) or `Options(metrics=MetricsConfig(...))`:

```python
from karu import App, MetricsConfig, Options, require_app

options = Options(
    metrics=MetricsConfig(path="/metrics", auth_token="scrape-secret"),
)
app = App(options)


def record_checkout() -> None:
    metrics = require_app().metrics
    if metrics is not None:
        metrics.counter(
            "app_checkouts_total",
            "Completed checkouts",
            label_names=("outcome",),
        ).inc(outcome="ok")
```

- Built-in metrics automatically track `karu_http_requests_total`, `karu_http_request_duration_seconds`, `karu_http_requests_in_flight`, DB connection pool gauges, `karu_queue_jobs_total` (by `queue` and `status`: `dispatched`, `processed`, `failed`), `karu_queue_depth` (the waiting and delayed jobs of each queue on the default connection), and `karu_queue_failed_jobs`, the number of failed jobs that a queue connection has stored.
- When `auth_token` is set, `/metrics` requires `Authorization: Bearer <token>`.
- `/metrics` is excluded from OpenAPI schemas.
- **Queue workers:** Each process counts its own work, so the `processed` and `failed` counts are in the `queue:work` process and not in the web server's `/metrics`. Start the worker with `--metrics-port=9100` (and `--metrics-host=0.0.0.0` if Prometheus runs on another host), and let Prometheus scrape it as a second target. The path and token are the same as for the web server, so set `METRICS_AUTH_TOKEN` before you open the port to other hosts. Give each worker on one host its own port.
- **Alert on failed jobs:** `karu_queue_failed_jobs` is counted in the store, so the web server reports it too, without a scrape of the workers: `karu_queue_failed_jobs > 0`. Every process that is scraped and reaches the store reports the same number, so use `max`, not `sum`. It covers the default queue connection and every other connection that several processes share, if the driver has `failed_count()`, as Karu's own do. `sync` and `discard` keep no failed jobs, and with `memory` each process only knows its own.
- **Multi-worker note:** Each web worker maintains its own in-process `MetricsRegistry`, so Karu warns when metrics are enabled with `WEB_CONCURRENCY > 1`.

## OpenTelemetry Tracing (`karu.tracing`)

Install `karu[otel]` and enable via `.env` (`TRACING_ENABLED=true`, `TRACING_SERVICE_NAME="my-app"`, `TRACING_ENDPOINT="http://127.0.0.1:4318/v1/traces"`) or `Options(tracer=OTelConfig(...))`:

```python
from karu import OTelConfig, Options, tracing

options = Options(
    tracer=OTelConfig(
        service_name="billing",
        otlp_endpoint="http://127.0.0.1:4318/v1/traces",
        sample_ratio=0.25,
    ),
)


async def sync_ledger(account_id: int) -> None:
    async with tracing.start("ledger.sync", account_id=account_id):
        ...
```

Key behaviours:

- **Zero global provider:** `OTelTracer` creates a per-`App` `TracerProvider` and never calls `trace.set_tracer_provider()`. Custom tracers implement the `TelemetryTracer` protocol from `karu.tracing`.
- **Automatic instrumentation:** HTTP requests (`http.request`), database queries (`db.query`), outbound `karu.httpclient` requests (`http.client`), queue dispatch/processing, workflows, and `karu.ai` agent runs all emit spans automatically.
- **W3C `traceparent` propagation:** `Kernel` extracts incoming `traceparent` headers onto `UnitScope`, and `karu.httpclient` forwards `traceparent` on outbound requests. A queued job continues the trace of the code that dispatched it: `queue.process`, its queries and its outbound requests are in the same trace, also for later tries, and for the jobs of chains and batches. What a job dispatches joins that trace too, so a workflow that sleeps for days, or a job that queues itself again, keeps one long trace. Set `TRACING_IGNORE_INCOMING_HEADERS=true` on public-facing services so external callers cannot force 100% sampling or forge trace IDs.
- **Secret redaction:** `OTelTracer` redacts span names, attributes, exception messages, and tracebacks using the same rules and `log_secret_keys` as `karu.log`.
- **Testing:** Pass `Options(tracer=RecordingTracer())` (from `karu.testing` or `karu.tracing`) and assert on `tracer.spans` or `tracer.find("http.request")`.

## Error Reporting Composition (`Errors`)

Both the app (`Options(errors=Errors(...))`) and packages (`registrar.errors(Errors(...))`) can attach error hooks without overwriting one another:

- **`report(exc, request)`:** Every registered reporter runs for unexpected exceptions and `5xx` `HttpError`s (unless ignored). Each hook is isolated so a failing reporter never suppresses other reporters.
- **`render(request, exc)`:** The app's renderer runs first, followed by package renderers in registration order, until one returns a `Response` (falling back to Karu's default renderer when all return `None`).

```python
from karu import Options
from karu.web import Errors, Request


async def report_to_tracker(exc: BaseException, request: Request) -> None:
    await tracker.capture(exc, request_id=request.request_id, path=request.path)


options = Options(errors=Errors(report=report_to_tracker))
```

## Operational Monitoring & Alerting Standard

Karu separates monitoring into three layers that work together without external SaaS lock-in:

1. **Probes:** Keep `Routes(health="/up", ready="/ready")` enabled so orchestrators detect dead processes (`/up`) and unhealthy DB/Redis or pending migrations (`/ready` -> `503`).
2. **Telemetry:** Ship JSON logs (`LOG_CHANNEL=stderr` or `daily`, `LogConfig(format="json")`) with `Options(log_secret_keys=...)`, enable Prometheus `/metrics` with `METRICS_AUTH_TOKEN`, attach OpenTelemetry (`karu[otel]`, `TracingConfig(ignore_incoming_headers=True)`), and forward unexpected exceptions via `Errors(report=...)`.
3. **Operational health (`karu-contrib[admin]`) & scheduled upkeep:**
   - Enable `AdminPackage(can_operate=...)` to inspect what **needs attention**: pending migrations, unreachable caches, queues with jobs waiting > 5 minutes (`app.queue.waiting_since()`), failed jobs, late/failed/unknown scheduled tasks, and failed or abandoned workflows (last 7 days).
   - Schedule proactive alerts and standard upkeep in `app/commands/schedule.py`:

```python
from karu.schedule import Schedule


def register(s: Schedule) -> None:
    s.command("admin:check", "--mail=ops@example.com").every_five_minutes()
    s.command("admin:prune-history", "--days=365").daily()
    s.command("workflow:recover").every_five_minutes()
    s.command("workflow:prune").daily()
    s.command("ai:prune", "--days=90").daily()
```

- `admin:check --mail=...` deduplicates alerts through a shared cache (Redis or database) and mails new problems immediately, repeat reminders daily, and increasing failure counts at most hourly.
- **External liveness check:** A stopped `schedule:work` cannot mail you about itself — also run `python main.py admin:check` (exits `1` when problems exist) or curl `/ready` from external cron or uptime monitoring.

## In-App Activity & Health Monitoring (`karu-contrib[monitor]`)

Install `karu-contrib[monitor]` and mount `MonitorPackage(can_view=...)` from `karu_contrib.monitor` in `Options(packages=...)` to inspect correlated requests, SQL queries (slow and N+1), exceptions, jobs, schedules, workflows, auth, logs, outbound HTTP, mail metadata, cache, commands, and broadcasts at `/monitor`, alongside `1h`/`6h`/`24h`/`7d` production aggregates and leaderboards.

- **Boot-time vs. runtime:** Only `MONITOR_ENABLED` and `MonitorPackage(...)` arguments are fixed at boot. Sampling (`monitor.sample_rate`, defaulting to `1.0` locally and `0.0` in production), error capture (`monitor.record_errors`), slow/N+1 thresholds, retention, and per-watcher toggles live on `karu.settings` and can be changed live at `/monitor/settings`.
- **Fail-closed access:** Outside `APP_ENV=local`, `/monitor` returns `403` unless `can_view` is configured.
- **Admin panel & testing:** Pass `pages=monitor_admin_pages()` from `karu_contrib.monitor.admin` to `AdminPackage(...)`, and use `karu_contrib.monitor.testing` (`assert_no_n_plus_one`, `assert_no_exceptions`, `assert_no_slow_queries`) in tests.

