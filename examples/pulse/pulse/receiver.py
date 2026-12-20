"""Standalone webhook receiver used by the integration tests and for manual demos.

``python -m pulse.receiver --port 8408 --secret topsecret``  (pure ASGI, no Karu involved so it
behaves like a third-party subscriber).

Routes: ``POST /ok`` always 200; ``POST /flaky/<n>`` answers 503 for the first ``n`` attempts of
each ``X-Pulse-Delivery`` then 200; ``POST /slow`` hangs for 30s; ``GET /received`` dumps the log.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
from collections import Counter
from typing import Any

import uvicorn

SECRET = os.environ.get("RECEIVER_SECRET", "topsecret-123")
RECEIVED: list[dict[str, Any]] = []
ATTEMPTS: Counter[tuple[str, str]] = Counter()


async def _body(receive: Any) -> bytes:
    chunks = []
    while True:
        msg = await receive()
        chunks.append(msg.get("body", b""))
        if not msg.get("more_body"):
            return b"".join(chunks)


async def _reply(send: Any, status: int, payload: Any) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return
    path: str = scope["path"]
    if scope["method"] == "GET" and path == "/received":
        await _reply(send, 200, RECEIVED)
        return
    if scope["method"] == "GET":
        await _reply(send, 200, {"ok": True})
        return
    headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
    body = await _body(receive)
    expected = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    delivery = headers.get("x-pulse-delivery", "?")
    ATTEMPTS[(path, delivery)] += 1
    RECEIVED.append(
        {
            "path": path,
            "delivery": delivery,
            "attempt": int(headers.get("x-pulse-attempt", "0")),
            "signature_valid": hmac.compare_digest(headers.get("x-pulse-signature", ""), expected),
            "payload": json.loads(body or b"{}"),
        }
    )
    if path == "/slow":
        await asyncio.sleep(30)
    if path.startswith("/flaky/") and ATTEMPTS[(path, delivery)] <= int(path.rsplit("/", 1)[1]):
        await _reply(send, 503, {"error": "try again"})
        return
    await _reply(send, 200, {"received": True})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8408)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
