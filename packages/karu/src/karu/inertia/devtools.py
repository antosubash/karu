"""Strictly local-only, host-checked Inertia DevTools request recorder."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from karu._internal.hostpattern import match_host

__all__ = ["DevToolsEntry", "DevToolsRecorder"]

_DEFAULT_LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")


def _strip_port(host: str) -> str:
    raw = host.strip()
    if raw.startswith("["):
        close = raw.find("]")
        if close != -1:
            return raw[1:close].lower()
    if raw.count(":") == 1:
        name, _, port = raw.rpartition(":")
        if port.isdigit():
            return name.lower()
    return raw.lower()


@dataclass(frozen=True, slots=True)
class DevToolsEntry:
    """Bounded snapshot recorded for an Inertia visit in local development."""

    timestamp: float
    method: str
    url: str
    host: str
    component: str
    status: int
    is_xhr: bool
    props_keys: tuple[str, ...]
    ssr_used: bool = False


class DevToolsRecorder:
    """Per-App bounded ring buffer active ONLY when APP_ENV == 'local' and host is allowed."""

    def __init__(
        self,
        *,
        max_entries: int = 50,
        allowed_hosts: Sequence[str] = (),
        app_env: str = "production",
    ) -> None:
        self._app_env = app_env
        self._allowed_hosts: tuple[str, ...] = tuple(allowed_hosts)
        self._entries: deque[DevToolsEntry] = deque(maxlen=max(1, max_entries))

    def is_enabled(self) -> bool:
        """Return True strictly when app_env is 'local'."""
        return self._app_env == "local"

    def is_host_allowed(self, host: str) -> bool:
        """Check whether host matches configured devtools_hosts (defaults to loopback)."""
        if not self.is_enabled():
            return False
        hostname = _strip_port(host)
        if not hostname:
            return False
        patterns = self._allowed_hosts if self._allowed_hosts else _DEFAULT_LOOPBACK_HOSTS
        return any(match_host(pattern, hostname) for pattern in patterns)

    def record(
        self,
        *,
        host: str,
        method: str,
        url: str,
        component: str,
        status: int,
        is_xhr: bool,
        props_keys: Sequence[str],
        ssr_used: bool = False,
    ) -> None:
        """Record an Inertia visit if and only if local and host-permitted."""
        if not self.is_host_allowed(host):
            return
        self._entries.append(
            DevToolsEntry(
                timestamp=time.time(),
                method=method,
                url=url,
                host=host,
                component=component,
                status=status,
                is_xhr=is_xhr,
                props_keys=tuple(props_keys),
                ssr_used=ssr_used,
            )
        )

    def entries(self) -> tuple[DevToolsEntry, ...]:
        """Return recorded entries (always empty outside APP_ENV='local')."""
        if not self.is_enabled():
            return ()
        return tuple(self._entries)

    def clear(self) -> None:
        """Drop all recorded entries."""
        self._entries.clear()
