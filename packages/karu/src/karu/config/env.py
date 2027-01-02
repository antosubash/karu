"""Non-mutating environment reader using dotenv_values overlaid with os.environ."""

from __future__ import annotations

import base64
import builtins
import math
import os
import re
import secrets
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import overload

from dotenv import dotenv_values

from karu._internal.json import SecretStr

_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|m|h)?$", re.IGNORECASE)
_UNIT_SECONDS: dict[str, float] = {
    "ms": 0.001,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
}
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

TESTING_DEFAULT_APP_KEY = "base64:a2FydS10ZXN0aW5nLWtleS1kby1ub3QtdXNlLWluLXA="

_DEFAULT_TESTING_ENV: dict[str, str] = {
    "APP_ENV": "testing",
    "APP_DEBUG": "true",
    "APP_URL": "http://localhost",
    "DB_URL": "sqlite+aiosqlite:///:memory:",
    "CACHE_DRIVER": "memory",
    "SESSION_DRIVER": "memory",
    "QUEUE_DRIVER": "sync",
    "SETTINGS_STORE": "memory",
    "WORKFLOW_STORE": "memory",
    "AI_CONVERSATION_STORE": "memory",
    "LOG_CHANNEL": "discard",
    # Deterministic, non-secret key so EncryptCookies/cookie sessions work in tests.
    "APP_KEY": TESTING_DEFAULT_APP_KEY,
}


def is_production_env(env: object) -> bool:
    """Return True when ``env`` designates a production environment."""
    return str(env or "").strip().lower() in ("production", "prod")


__all__ = [
    "TESTING_DEFAULT_APP_KEY",
    "Env",
    "find_root",
    "is_production_env",
    "parse_duration",
    "read_env",
    "read_testing_env",
]


def parse_duration(raw: str) -> float:
    """Parse a non-negative duration string (bare seconds or ms/s/m/h suffix)."""
    cleaned = raw.strip()
    match = _DURATION_RE.match(cleaned)
    if match is None:
        raise ValueError(f"Invalid duration value: {raw!r}")
    amount = float(match.group(1))
    unit = (match.group(2) or "s").lower()
    seconds = amount * _UNIT_SECONDS[unit]
    if not math.isfinite(seconds):
        raise ValueError(f"Non-finite duration value: {raw!r}")
    return seconds


class Env:
    """Immutable snapshot of environment values with error-collecting typed getters."""

    __slots__ = ("_read", "_source", "_values", "dotenv_path", "errors", "root")

    def __init__(
        self,
        values: Mapping[str, str | None],
        *,
        root: Path | None = None,
        dotenv_path: Path | None = None,
    ) -> None:
        self._values: dict[str, str] = {k: v for k, v in values.items() if v is not None}
        self.root: Path | None = root
        #: The ``.env`` file these values were read from (``None``: no file was loaded).
        self.dotenv_path: Path | None = dotenv_path
        self.errors: builtins.list[ValueError] = []
        self._source: str | None = None
        self._read: set[str] = set()

    @contextmanager
    def attributed(self, source: str) -> Generator[None]:
        """Prefix env errors raised inside the block with ``source`` (e.g. a Package name)."""
        previous, self._source = self._source, source
        try:
            yield
        finally:
            self._source = previous

    def _report(self, message: str) -> None:
        if self._source is not None:
            message = f"[{self._source}] {message}"
        if not any(str(e) == message for e in self.errors):
            self.errors.append(ValueError(message))

    def report(self, message: str) -> None:
        """Record a configuration problem (deduplicated, attributed to the active Package)."""
        self._report(message)

    def _raw(self, key: str) -> str | None:
        self._read.add(key)
        return self._values.get(key)

    def has(self, key: str) -> builtins.bool:
        self._read.add(key)
        return key in self._values

    def read_names(self) -> frozenset[str]:
        """The names asked for so far: settings this app has a use for."""
        return frozenset(self._read)

    @overload
    def get(self, key: str, default: str) -> str: ...
    @overload
    def get(self, key: str, default: None = None) -> str | None: ...
    def get(self, key: str, default: str | None = None) -> str | None:
        """Return the raw value for ``key`` or ``default`` (None) when unset."""
        value = self._raw(key)
        return default if value is None else value

    def require(self, key: str) -> str:
        """Return the value for ``key``; record a startup error if unset or blank."""
        raw = self._raw(key)
        if raw is None or not raw.strip():
            self._report(f"{key} is required but not set")
            return ""
        return raw

    def string(self, key: str, default: str = "") -> str:
        """Return the value for ``key``, or ``default`` when it is unset or blank."""
        raw = self._raw(key)
        return default if raw is None or not raw.strip() else raw

    def choice(self, key: str, default: str, choices: Collection[str]) -> str:
        """Return the entry of ``choices`` that ``key`` names (case-insensitive), or ``default``.

        Any other value is recorded as a startup error.
        """
        raw = self.string(key).strip()
        if not raw:
            return default
        for option in choices:
            if option.lower() == raw.lower():
                return option
        self._report(f"Unsupported {key}: {raw!r}. Use one of: {', '.join(choices)}.")
        return default

    def int_(self, key: str, default: builtins.int = 0) -> builtins.int:
        """Return the integer value for ``key``, or ``default`` when unset or blank."""
        raw = self._raw(key)
        if raw is None or not raw.strip():
            return default
        try:
            return int(raw.strip())
        except ValueError:
            self._report(f"Invalid integer for {key}: {raw!r}")
            return default

    def int(self, key: str, default: builtins.int = 0) -> builtins.int:
        """Return the integer value for ``key``, or ``default`` when unset or blank."""
        return self.int_(key, default)

    def float_(self, key: str, default: builtins.float = 0.0) -> builtins.float:
        """Return the finite float value for ``key``, or ``default`` when unset or blank."""
        raw = self._raw(key)
        if raw is None or not raw.strip():
            return default
        try:
            value = float(raw.strip())
        except ValueError:
            self._report(f"Invalid float for {key}: {raw!r}")
            return default
        if not math.isfinite(value):
            self._report(f"Non-finite float for {key}: {raw!r}")
            return default
        return value

    def float(self, key: str, default: builtins.float = 0.0) -> builtins.float:
        """Return the finite float value for ``key``, or ``default`` when unset or blank."""
        return self.float_(key, default)

    def bool_(self, key: str, default: builtins.bool = False) -> builtins.bool:
        """Return the boolean value for ``key``, or ``default`` when unset or blank."""
        raw = self._raw(key)
        if raw is None or not raw.strip():
            return default
        normalized = raw.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
        self._report(f"Invalid boolean for {key}: {raw!r}")
        return default

    def bool(self, key: str, default: builtins.bool = False) -> builtins.bool:
        """Return the boolean value for ``key``, or ``default`` when unset or blank."""
        return self.bool_(key, default)

    def duration(self, key: str, default: builtins.float = 0.0) -> builtins.float:
        raw = self._raw(key)
        if raw is None or not raw.strip():
            return default
        try:
            return parse_duration(raw)
        except ValueError:
            self._report(f"Invalid duration for {key}: {raw!r}")
            return default

    def list_(
        self,
        key: str,
        default: tuple[str, ...] = (),
        *,
        sep: str = ",",
    ) -> tuple[str, ...]:
        """Return a tuple of stripped items split on ``sep``, or ``default`` when unset."""
        raw = self._raw(key)
        if raw is None:
            return default
        cleaned = raw.strip()
        if not cleaned:
            return ()
        return tuple(item.strip() for item in cleaned.split(sep) if item.strip())

    def list(
        self,
        key: str,
        default: tuple[str, ...] = (),
        *,
        sep: str = ",",
    ) -> tuple[str, ...]:
        """Return a tuple of stripped items split on ``sep``, or ``default`` when unset."""
        return self.list_(key, default, sep=sep)

    def secret(self, key: str, default: str = "") -> SecretStr:
        value = self._raw(key)
        return SecretStr(default if value is None else value)

    def as_dict(self) -> dict[str, str]:
        return dict(self._values)


def find_root(start: Path | None = None) -> Path:
    """Locate the application root by walking upward for pyproject.toml or .env."""
    origin = (Path.cwd() if start is None else start).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / "pyproject.toml").is_file() or (candidate / ".env").is_file():
            return candidate
    return origin


def read_env(root: Path | None = None) -> Env:
    """Read root/.env with dotenv_values and overlay an immutable os.environ snapshot.

    ``root`` defaults to :func:`find_root` (walking up from the current directory);
    ``karu.run()`` and ``Options(base_path=...)`` pass the application's own directory.
    The loaded file (or ``None``) is recorded on ``Env.dotenv_path`` and shown by ``info``.
    """
    app_root = find_root() if root is None else root.resolve()
    dotenv_path = app_root / ".env"
    loaded = dotenv_path.is_file()
    file_values = dotenv_values(dotenv_path) if loaded else {}
    merged: dict[str, str | None] = {k: v for k, v in file_values.items() if v is not None}
    merged.update(os.environ)
    return Env(merged, root=app_root, dotenv_path=dotenv_path if loaded else None)


def read_testing_env(
    overrides: Mapping[str, str] | None = None,
    *,
    root: Path | None = None,
) -> Env:
    """Build an isolated testing Env without reading host .env or mutating os.environ."""
    values = dict(_DEFAULT_TESTING_ENV)
    if overrides:
        values.update(overrides)
        # An explicit APP_ENV wins over testing defaults (production => not debug, unique key).
        is_prod = is_production_env(overrides.get("APP_ENV", ""))
        if is_prod and "APP_DEBUG" not in overrides:
            values["APP_DEBUG"] = "false"
        if is_prod and "APP_KEY" not in overrides:
            values["APP_KEY"] = "base64:" + base64.b64encode(secrets.token_bytes(32)).decode(
                "ascii"
            )
    return Env(values, root=root)
