# Auction House — Karu sample app (real-time bidding under contention)

Probes Karu's distributed + real-time features: Redis atomic locks and Postgres row locks around
bid placement across **two uvicorn processes**, a Redis-backed rate limiter, scheduler election
(`on_one_server` + `without_overlapping`), a queue worker, WebSockets (`karu.reverb` `ChannelHub`:
public / private / presence), an SSE fallback and a DB-polling cross-node relay `Tick`.
Core features: token auth (argon2, throttled login), `Ability` policies, Pydantic validation with
`Sometimes[T]`/`Unique`/`Exists`/Precognition, events + queued listener, queued mail (Jinja text
views), models/relations/factories/seeders/migrations, `number`/`str`/`date` helpers,
`client.travel()`. Bugs and DX gaps found: **[FINDINGS.md](FINDINGS.md)**.

## Layout
`main.py` (CLI) · `auction/bootstrap.py` (all wiring) · `auction/routes.py` · `handlers/` ·
`services/` (bidding, closing, lock) · `realtime/` (hub, ws, sse, relay, `RealtimePackage`) ·
`models/` · `migrations/` · `policies.py` · `validation.py` · `listeners.py` · `mail.py` ·
`schedule.py` · `commands.py` · `tests/`.

## Run (Redis db 1 + Postgres `auction`)
```bash
cd examples/auction
cp .env.example .env && uv run --project ../.. karu key:generate --env-file=.env   # sets APP_KEY
P="uv run --project ../.. python main.py"
$P migrate && $P db:seed --force                      # demo users: admin@auction.test / secret-password-1
$P serve --port=8101 &                                # web node A
$P serve --port=8102 &                                # web node B (same DB/Redis)
$P queue:work --queue=mail,default &                  # worker (outbid + won/sold mail)
$P schedule:work &                                    # scheduler (run a 2nd one: only one closes each auction)
$P auction:close-expired                              # same job as a command (idempotent)
```
API: `POST /api/auth/register|login` → `{token}` (send `Authorization: Bearer`), `GET /api/auctions`,
`POST /api/auctions/{id}/bids {"amount": cents}`, `GET /api/auctions/{id}/feed` (SSE),
`ws://host/ws?token=…` with `{"action":"subscribe","channel":"auctions" | "private-auction.<id>" |
"presence-auction.<id>"}`. Money is integer cents. `AUCTION_LOCK_MODE=both|redis|row|none`
(`none` is the deliberately unsafe control).

## Tests
```bash
uv run pytest examples/auction/tests                       # everything (integration skips w/o services)
uv run pytest examples/auction/tests -m "not integration"  # in-process tier only
uv run pytest examples/auction/tests -m integration        # real processes (needs Redis db1 + Postgres)
uv run ruff check examples/auction && uv run ruff format --check examples/auction
uv run ty check examples/auction --extra-search-path examples/auction
```
Integration tests use ports 8101/8102, reset only `auction:*`/`karu_q:*` keys in Redis db 1 and
re-create the `auction` database schema, and always kill every process they spawn.
