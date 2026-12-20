# Pulse — metrics ingest & alerting hub (Karu example #4)

API-only app (no Inertia) that exercises Karu's distributed and real-time features:
high-concurrency ingest into Postgres, replica reads with sticky writes, Redis rate limiting /
cache / queue, queued alert fan-out to webhooks, SSE live dashboards, ticks and the scheduler.

Run everything from `/home/user/karu` (never `uv sync`). Ports 8401–8409, Redis DB 4, Postgres `pulse`.

## Processes

```bash
cd examples/pulse && cp .env.example .env   # set APP_KEY (uv run karu key:generate --show)
R="uv run --project /home/user/karu python main.py"

$R migrate --force && $R db:seed                 # schema + demo key (printed by the seeder)
$R serve                                         # API on :8401 (second copy: SERVER_PORT=8402 $R serve)
$R queue:work --queue=alerts,webhooks            # alert fan-out + webhook delivery (set PULSE_TICKS=0)
$R schedule:run                                  # run every minute (cron) — rollups + pruning
uv run --project /home/user/karu python -m pulse.receiver --port 8408   # webhook receiver
```

`pulse:create-key NAME`, `pulse:rollup`, `pulse:prune` are console commands. `PULSE_TICKS=0` disables the
in-process rollup tick (a Karu limitation: ticks run in *every* process, see FINDINGS #5).

## API

Keyed (`Authorization: Bearer pk_…`): `POST /api/ingest`, `GET /api/summary|metrics|rollups|events`,
`GET /api/events/export` (NDJSON), `POST /api/share` (signed SSE URL), rules/webhooks/alerts/deliveries.
Admin (`PULSE_ADMIN_TOKEN`): `/api/admin/keys`, `/api/admin/stats`. Signed: `/api/stream[/{metric}]` (SSE).

## Demos

* **Two-process rate limit:** run servers on 8401 and 8402 with a key limited to 10/min; alternate requests —
  the 11th returns 429 regardless of which process serves it (`PULSE_THROTTLE=karu` shows FINDINGS #1).
* **Alert pipeline:** create a webhook to `http://127.0.0.1:8408/flaky/2` and a rule; ingest breaching events;
  the worker delivers on attempt 3 (HMAC `X-Pulse-Signature`).

## Tests

```bash
uv run pytest examples/pulse/tests                    # in-process + integration (skips if PG/Redis down)
uv run ruff check examples/pulse && uv run ruff format --check examples/pulse
uv run ty check examples/pulse --extra-search-path examples/pulse
```

`test_pulse_integration_*.py` spawn real uvicorn / worker / receiver / `schedule:run` processes and always kill them.

## Env vars

See `.env.example`. Pulse-specific: `PULSE_ADMIN_TOKEN`, `PULSE_TRUSTED_HOSTS`, `PULSE_DEFAULT_RATE_LIMIT`,
`PULSE_RATE_WINDOW`, `PULSE_SAMPLE_ODDS` (lottery), `PULSE_PRUNE_ODDS`, `PULSE_ROLLUP_INTERVAL`,
`PULSE_ALERT_COOLDOWN`, `PULSE_WEBHOOK_TIMEOUT`, `PULSE_THROTTLE` (`atomic`|`karu`), `PULSE_TICKS`.
