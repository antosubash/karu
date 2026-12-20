"""Relay settings parsed from the immutable Karu ``Env`` snapshot with error collection."""

from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass

from karu.config import Config, Env

__all__ = ["BRIDGE_DRIVERS", "RelaySettings", "parse_settings"]

BRIDGE_DRIVERS = frozenset({"memory", "redis"})
_PREFIX_RE = re.compile(r"^[a-z0-9_.-]+:$")


@dataclass(frozen=True, slots=True)
class RelaySettings:
    """Per-App relay/bridge settings (never module-global)."""

    node_id: str
    driver: str = "memory"
    redis_connection: str = "default"
    prefix: str = "relay:"
    outbox_size: int = 256
    heartbeat: float = 1.0
    presence_ttl: float = 5.0
    history_max: int = 1000
    encrypt_wire: bool = True
    digest_from: str = "relay@example.com"

    def key(self, *parts: str) -> str:
        """Build a namespaced Redis key or pub/sub channel (always ``relay:``-prefixed)."""
        return self.prefix + ":".join(parts)


def _default_node_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def parse_settings(env: Env, config: Config) -> tuple[RelaySettings, list[Exception]]:
    """Parse settings and return *all* problems found (boot collects them into StartupError).

    ``Env`` typed getters append parse failures to ``env.errors``. Because ``App`` drains
    ``env.errors`` *before* packages register (see FINDINGS.md #1), we move any new
    errors produced here into the returned list so they still fail boot.
    """
    before = len(env.errors)
    driver = env.string("RELAY_BRIDGE", "memory").strip().lower()
    settings = RelaySettings(
        node_id=env.string("RELAY_NODE_ID", "").strip() or _default_node_id(),
        driver=driver,
        redis_connection=env.string("RELAY_REDIS_CONNECTION", "default").strip() or "default",
        prefix=env.string("RELAY_PREFIX", "relay:").strip(),
        outbox_size=env.int_("RELAY_OUTBOX_SIZE", 256),
        heartbeat=env.duration("RELAY_HEARTBEAT", 1.0),
        presence_ttl=env.duration("RELAY_PRESENCE_TTL", 5.0),
        history_max=env.int_("RELAY_HISTORY_MAX", 1000),
        encrypt_wire=env.bool_("RELAY_ENCRYPT_WIRE", True),
        digest_from=env.string("RELAY_DIGEST_FROM", "relay@example.com"),
    )
    problems: list[Exception] = list(env.errors[before:])
    del env.errors[before:]
    problems.extend(_validate(settings, config))
    return settings, problems


def _validate(s: RelaySettings, config: Config) -> list[Exception]:
    problems: list[Exception] = []
    if s.driver not in BRIDGE_DRIVERS:
        problems.append(
            ValueError(f"RELAY_BRIDGE must be one of {sorted(BRIDGE_DRIVERS)}, got {s.driver!r}.")
        )
    if s.driver == "redis" and not config.redis.url.get_secret_value().strip():
        problems.append(
            ValueError("RELAY_BRIDGE=redis requires REDIS_URL (the bridge needs pub/sub).")
        )
    if not _PREFIX_RE.match(s.prefix) or not s.prefix.startswith("relay"):
        problems.append(
            ValueError(f"RELAY_PREFIX must look like 'relay:' or 'relay-x:', got {s.prefix!r}.")
        )
    if s.outbox_size < 1:
        problems.append(ValueError("RELAY_OUTBOX_SIZE must be >= 1."))
    if s.history_max < 1:
        problems.append(ValueError("RELAY_HISTORY_MAX must be >= 1."))
    if s.heartbeat <= 0:
        problems.append(ValueError("RELAY_HEARTBEAT must be > 0."))
    if s.presence_ttl < 2 * s.heartbeat:
        problems.append(
            ValueError("RELAY_PRESENCE_TTL must be at least 2x RELAY_HEARTBEAT to avoid flapping.")
        )
    if s.encrypt_wire and not config.app.key.get_secret_value().strip():
        problems.append(
            ValueError("RELAY_ENCRYPT_WIRE=true requires APP_KEY (bridge frames are AES-GCM).")
        )
    return problems
