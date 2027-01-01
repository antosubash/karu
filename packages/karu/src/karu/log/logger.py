"""Per-App structlog wrapped loggers and COW UnitScope logging helpers."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import threading
from collections.abc import Callable, Collection, MutableMapping, Sequence
from datetime import date, timedelta
from io import FileIO
from pathlib import Path
from typing import Any, Literal, TextIO

import pydantic_core
import structlog

from karu._internal.clock import SystemClock
from karu._internal.scope import (
    current_unit,
    drop_cow_attrs,
    get_hidden_log_attrs,
    get_log_attrs,
    merge_cow_attrs,
    set_hidden_log_attrs,
    set_log_attrs,
)
from karu.config.models import LogConfig
from karu.log.scrubber import make_scrub_processor

type LogHandler = Callable[[Any], Any]

_LEVEL_MAP: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

__all__ = [
    "LogHandler",
    "attrs",
    "create_logger",
    "debug",
    "error",
    "exception",
    "hidden",
    "info",
    "logger",
    "value",
    "warning",
    "with_",
    "with_hidden",
    "without",
    "without_hidden",
    "wrap",
]


class _DiscardSink:
    """No-op sink used by the discard/null channel."""

    def msg(self, message: str) -> None:
        return None

    debug = info = warn = warning = err = error = fatal = exception = critical = msg


class _StreamSink(structlog.PrintLogger):
    """Print each line to a stream, and go on without the log when it can't be written."""

    def msg(self, message: str) -> None:
        with contextlib.suppress(OSError):  # a full disk or a reader that is gone
            super().msg(message)

    log = debug = info = warn = warning = err = error = msg
    fatal = failure = exception = critical = msg


class _DailyFileSink:
    """Append each line to ``<name>-YYYY-MM-DD<suffix>`` (UTC) and keep ``days`` of them.

    No file is ever renamed and each line is one append, so several processes can log to it.
    """

    def __init__(self, path: Path, *, days: int = 14) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._days = days
        self._clock = SystemClock()
        self._lock = threading.RLock()  # garbage collection can log in the middle of a write
        self._day: date | None = None
        self._file: FileIO | None = None
        self._open(self._clock.now().date())  # fail at startup when the file can't be written
        self._close()

    def msg(self, message: str) -> None:
        line = f"{message}\n".encode(errors="backslashreplace")
        day = self._clock.now().date()
        try:
            with self._lock:
                file = self._file
                if file is None or day != self._day:
                    file = self._open(day)
                file.write(line)
        except OSError as exc:  # a full disk must not fail the request that logs
            with contextlib.suppress(Exception):
                sys.stderr.write(f"Can't write the log file: {exc}\n{message}\n")

    def _open(self, day: date) -> FileIO:
        self._close()
        dated = self._path.with_name(f"{self._path.stem}-{day.isoformat()}{self._path.suffix}")
        self._file, self._day = FileIO(dated, "ab"), day
        if 0 < self._days <= day.toordinal():
            self._delete_before(day - timedelta(days=self._days - 1))
        return self._file

    def _delete_before(self, oldest: date) -> None:
        prefix = f"{self._path.stem}-"
        candidates: list[Path] = []
        with contextlib.suppress(OSError):  # a folder can be writable but not readable
            candidates = list(self._path.parent.iterdir())
        for candidate in candidates:
            if candidate.suffix != self._path.suffix or not candidate.stem.startswith(prefix):
                continue
            with contextlib.suppress(ValueError, OSError):
                text = candidate.stem.removeprefix(prefix)
                day = date.fromisoformat(text)
                if day < oldest and day.isoformat() == text:  # it reads "20260701" as well
                    candidate.unlink()

    def _close(self) -> None:
        file, self._file = self._file, None
        if file is not None:
            file.close()

    def close(self) -> None:
        with self._lock:
            self._close()

    debug = info = warn = warning = err = error = fatal = exception = critical = msg


def _inject_scope_attrs(
    wrapped: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    for key, val in get_log_attrs():
        event_dict.setdefault(key, val)
    return event_dict


def _sink_kind(channel: str) -> Literal["discard", "daily", "stderr"]:
    """Where a ``LOG_CHANNEL`` name writes; stderr when it is unknown."""
    name = channel.strip().lower()
    if name in ("discard", "null"):
        return "discard"
    return "daily" if name == "daily" else "stderr"


def shows_errors_on_stderr(config: LogConfig) -> bool:
    """Whether an error logged with ``config`` appears on stderr."""
    return _sink_kind(config.channel) == "stderr" and level_number(config.level) <= logging.ERROR


def _writes_json(config: LogConfig, env: str) -> bool:
    """``LogConfig.format``, or without one JSON everywhere but in ``local``."""
    fmt = config.format.strip().lower()
    if fmt in ("json", "console"):
        return fmt == "json"
    return env.strip().lower() != "local"


def json_lines_on_stderr(config: LogConfig, env: str) -> bool:
    """Whether an info line logged with ``config`` comes out on stderr as JSON."""
    return (
        _writes_json(config, env)
        and _sink_kind(config.channel) == "stderr"
        and level_number(config.level) <= logging.INFO
    )


def _build_sink(
    config: LogConfig,
    *,
    stream: TextIO | None = None,
    root: Path | None = None,
) -> Any:
    kind = _sink_kind(config.channel)
    if kind == "discard":
        return _DiscardSink()
    if kind == "daily":
        log_path = Path(config.path)
        if not log_path.is_absolute() and root is not None:
            log_path = root / log_path
        return _DailyFileSink(log_path, days=config.days)
    return _StreamSink(file=stream if stream is not None else sys.stderr)


def level_number(name: str) -> int:
    """The stdlib number for a ``LOG_LEVEL`` name; ``INFO`` when it is unknown."""
    return _LEVEL_MAP.get(name.strip().upper(), logging.INFO)


# Characters that could rewrite what a terminal shows, such as the start of an escape sequence.
_CONTROL_CHARACTERS = {
    code: repr(chr(code))[1:-1]
    for code in (*range(0x20), *range(0x7F, 0xA0))
    if chr(code) not in "\n\t"
}


def _show_control_characters(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Write control characters as ``\\x1b``, where the console renderer prints text as it is.

    The next lines of a message are indented, so they don't look like entries of their own.
    """
    shown: dict[str, Any] = {}
    for key, value in event_dict.items():
        if isinstance(value, str):
            value = value.translate(_CONTROL_CHARACTERS)
            if key == "event":
                value = value.replace("\n", "\n    ")
        shown[key.translate(_CONTROL_CHARACTERS).replace("\n", "\\n")] = value
    return shown


def _serialize_json_log(
    event_dict: Any,
    *,
    default: Callable[[Any], Any] | None = None,
    **kwargs: Any,
) -> str:
    """Render a scrubbed log event dict with ``pydantic_core`` instead of stdlib ``json``."""
    if kwargs:
        return json.dumps(event_dict, default=default, **kwargs)
    try:
        return pydantic_core.to_json(event_dict, fallback=default).decode("utf-8")
    except pydantic_core.PydanticSerializationError:
        return json.dumps(event_dict, default=default)


def create_logger(
    config: LogConfig | None = None,
    *,
    env: str = "production",
    stream: TextIO | None = None,
    handlers: Sequence[LogHandler] = (),
    root: Path | None = None,
    extra_processors: Sequence[structlog.typing.Processor] = (),
    extra_secret_keys: Collection[str] = (),
) -> Any:
    """Create an isolated per-App logger via structlog.wrap_logger (no global config)."""
    cfg = LogConfig() if config is None else config
    min_level = level_number(cfg.level)
    renderers: tuple[structlog.typing.Processor, ...] = (
        (structlog.processors.JSONRenderer(serializer=_serialize_json_log),)
        if _writes_json(cfg, env)
        else (_show_control_characters, structlog.dev.ConsoleRenderer(colors=False))
    )
    processors: list[structlog.typing.Processor] = [
        _inject_scope_attrs,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        make_scrub_processor(extra_secret_keys),
        *extra_processors,
        *renderers,
    ]
    sink = _build_sink(cfg, stream=stream, root=root)
    wrapped: Any = structlog.wrap_logger(
        sink,
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(min_level),
        cache_logger_on_first_use=False,
    )
    for handler in handlers:
        wrapped = handler(wrapped)
    return wrapped


def wrap(target: Any, handler: LogHandler) -> Any:
    """Wrap a logger instance through a custom LogHandler callback."""
    return handler(target)


def logger() -> Any:
    """Return the active App logger, or a fresh local stderr logger when unscoped."""
    unit = current_unit()
    if unit is not None:
        app_logger = getattr(unit.app, "logger", None)
        if app_logger is not None:
            return app_logger
    return create_logger(LogConfig(channel="stderr"), env="local")


def with_(**new_attrs: Any) -> None:
    """Attach copy-on-write structured log attributes to the current context."""
    set_log_attrs(merge_cow_attrs(get_log_attrs(), new_attrs))


def without(*keys: str) -> None:
    """Remove structured log attribute keys from the current context."""
    set_log_attrs(drop_cow_attrs(get_log_attrs(), keys))


def value(key: str, default: Any = None) -> Any:
    """Return a single structured log attribute from the current context."""
    return dict(get_log_attrs()).get(key, default)


def attrs() -> dict[str, Any]:
    """Return a shallow dict copy of the current context's structured log attributes."""
    return dict(get_log_attrs())


def with_hidden(**new_attrs: Any) -> None:
    """Attach hidden (job-propagated, non-rendered) attributes to the current context."""
    set_hidden_log_attrs(merge_cow_attrs(get_hidden_log_attrs(), new_attrs))


def hidden() -> dict[str, Any]:
    """Return a shallow dict copy of the current context's hidden log attributes."""
    return dict(get_hidden_log_attrs())


def without_hidden(*keys: str) -> None:
    """Remove hidden attribute keys from the current context."""
    set_hidden_log_attrs(drop_cow_attrs(get_hidden_log_attrs(), keys))


def debug(event: str, **kw: Any) -> None:
    logger().debug(event, **kw)


def info(event: str, **kw: Any) -> None:
    logger().info(event, **kw)


def warning(event: str, **kw: Any) -> None:
    logger().warning(event, **kw)


def error(event: str, **kw: Any) -> None:
    logger().error(event, **kw)


def exception(event: str, **kw: Any) -> None:
    logger().exception(event, **kw)
