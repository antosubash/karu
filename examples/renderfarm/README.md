# Render Farm (Karu example #2)

Distributed render pipeline: upload a scene, split into frame jobs, process on workers, assemble output, stream progress over SSE.

Infra assumed: Redis `redis://127.0.0.1:6379/2` (prefix `renderfarm:`), Postgres `postgresql://postgres@127.0.0.1:5432/renderfarm`, ports 8201-8209.
Copy `.env.example` to `.env`. Run everything from `examples/renderfarm` with `uv run --project /home/user/karu python main.py ...`.

```bash
python main.py migrate                      # create tables
python main.py serve --port=8201            # web + SSE (GET /api/renders/{id}/events)
python main.py queue:work --queues=frames,assemble,notify --concurrency=4   # run several of these
python main.py queue:work --connection=redis --queues=frames,assemble,notify
python main.py renderfarm:demo --frames=8 --connection=redis [--poison --flaky]
python main.py renderfarm:stats
python main.py renderfarm:probe --kind=unique --key=a --count=5
python main.py renderfarm:sweep --isolated  # only one concurrent run
python main.py queue:failed | queue:retry all | queue:forget <id> | queue:flush | queue:clear
```

Unique jobs, `WithoutOverlapping`, `RateLimited` and `--isolated` need `CACHE_DRIVER=redis`. Batches need `QUEUE_DRIVER=database`; the redis queue is an extra connection.

## Tests
```bash
cd /home/user/karu
uv run pytest examples/renderfarm/tests                      # in-process + integration (skips if Redis/Postgres down)
uv run pytest examples/renderfarm/tests -m "not integration" # in-process only
```
Integration tests spawn a server on 8201 and real worker processes, and kill them on exit. See `FINDINGS.md` for framework issues found.
