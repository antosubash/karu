# karu-monitor

In-app activity inspector and health monitor for [Karu](https://github.com/antosubash/karu) applications.

## Setup

Add `MonitorPackage()` to `Options(packages=...)` in `app/bootstrap.py` and run migrations:

```python
from karu import Options
from karu_monitor import MonitorPackage

options = Options(
    packages=(
        MonitorPackage(
            path="/monitor",
            can_view=lambda user: user.is_admin,  # required outside APP_ENV=local
        ),
    ),
)
```

```bash
uv run python main.py migrate
```

## Boot-Time vs. Runtime Configuration

Only `MONITOR_ENABLED` (`true` by default) and `MonitorPackage(...)` options (`path`, `can_view`, `can_manage`, `session`, `brand`) are fixed at boot.

Everything else is registered on `karu.settings` and can be changed live without restarting at **`/monitor/settings`** (or via `python main.py settings:set`):

- `monitor.recording` — pause/resume recording
- `monitor.sample_rate` — fraction (`0.0`–`1.0`) of normal batches to store (`1.0` locally, `0.0` in production)
- `monitor.record_errors` — always record 5xx responses and uncaught exceptions
- `monitor.slow_request_ms` / `monitor.slow_query_ms` — slow thresholds in milliseconds
- `monitor.n_plus_one_threshold` — duplicate normalized SQL queries per batch before flagging `n+1`
- `monitor.max_payload_bytes` — maximum stored payload size before truncation
- `monitor.ignored_paths` — comma-separated path prefixes to skip
- `monitor.retention_hours` — retention window used by `monitor:prune`
- `monitor.watch_requests`, `monitor.watch_queries`, `monitor.watch_exceptions` — per-watcher toggles

## Commands

- `python main.py monitor:prune [--hours=24]` — delete entries older than the retention window
- `python main.py monitor:clear` — delete all recorded entries
- `python main.py monitor:pause` / `python main.py monitor:resume` — toggle `monitor.recording`
