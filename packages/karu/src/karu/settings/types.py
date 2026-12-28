"""Core types, definitions, validation, and store protocol for Karu runtime settings."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from karu._internal.json import json_value

__all__ = [
    "Setting",
    "SettingStore",
    "parse_setting_input",
    "register_setting_definition",
    "resolve_setting_key",
    "validate_setting_key",
    "validate_setting_value",
]

_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_TRUE_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off", ""})


def validate_setting_key(key: str) -> str:
    """Validate and normalize a setting key (e.g. ``'app.name'``)."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"Setting key must be a non-empty string, got {key!r}.")
    cleaned = key.strip()
    if _KEY_RE.match(cleaned) is None or ".." in cleaned or cleaned.endswith("."):
        raise ValueError(
            f"Invalid setting key {key!r}: use letters, digits, '.', '_' or '-' (1-128 chars)."
        )
    return cleaned


def resolve_setting_key(key: str | Setting[Any]) -> str:
    """Return the validated string key for a ``str`` or ``Setting`` definition."""
    if isinstance(key, Setting):
        return key.key
    return validate_setting_key(key)


@dataclass(frozen=True, slots=True)
class Setting[T]:
    """Typed definition of a runtime-editable application setting."""

    key: str
    default: T
    label: str = ""
    description: str = ""
    group: str = ""
    choices: tuple[Any, ...] = ()
    validator: Callable[[T], Any] | None = None
    secret: bool = False

    def __post_init__(self) -> None:
        cleaned_key = validate_setting_key(self.key)
        object.__setattr__(self, "key", cleaned_key)
        if not isinstance(self.default, (bool, int, float, str)):
            raise TypeError(
                f"Setting {cleaned_key!r} default must be bool, int, float, or str, "
                f"got {type(self.default).__name__}."
            )
        if isinstance(self.default, float) and not math.isfinite(self.default):
            raise ValueError(f"Setting {cleaned_key!r} default must be a finite number.")
        if self.choices and self.default not in self.choices:
            raise ValueError(
                f"Setting {cleaned_key!r} default {self.default!r} is not in choices "
                f"{self.choices!r}."
            )
        if not self.label:
            tail = cleaned_key.rsplit(".", 1)[-1]
            object.__setattr__(self, "label", tail.replace("_", " ").replace("-", " ").capitalize())
        if not self.group:
            head = cleaned_key.split(".", 1)[0] if "." in cleaned_key else "general"
            object.__setattr__(self, "group", head)

    @property
    def kind(self) -> str:
        """Return the value kind: ``'bool'``, ``'int'``, ``'float'``, or ``'str'``."""
        if isinstance(self.default, bool):
            return "bool"
        if isinstance(self.default, int):
            return "int"
        if isinstance(self.default, float):
            return "float"
        return "str"


def validate_setting_value(definition: Setting[Any], value: Any) -> Any:
    """Validate and normalize ``value`` against ``definition``."""
    kind = definition.kind
    normalized: Any
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"Setting {definition.key!r} expects a bool, got {value!r}.")
        normalized = value
    elif kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"Setting {definition.key!r} expects an integer, got {value!r}.")
        normalized = value
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Setting {definition.key!r} expects a number, got {value!r}.")
        normalized = float(value)
        if not math.isfinite(normalized):
            raise ValueError(f"Setting {definition.key!r} must be a finite number, got {value!r}.")
    else:
        if not isinstance(value, str):
            raise ValueError(f"Setting {definition.key!r} expects a string, got {value!r}.")
        normalized = value

    if definition.choices and normalized not in definition.choices:
        allowed = ", ".join(repr(c) for c in definition.choices)
        raise ValueError(
            f"Setting {definition.key!r} must be one of {allowed}, got {normalized!r}."
        )
    if definition.validator is not None:
        checked = definition.validator(normalized)
        if checked is not None:
            normalized = checked
    return json_value(normalized)


def parse_setting_input(definition: Setting[Any], raw: str) -> Any:
    """Parse a string form or CLI input according to ``definition`` and validate it."""
    kind = definition.kind
    text = raw.strip()
    parsed: Any
    if kind == "bool":
        lowered = text.lower()
        if lowered in _TRUE_STRINGS:
            parsed = True
        elif lowered in _FALSE_STRINGS:
            parsed = False
        else:
            raise ValueError(f"Setting {definition.key!r} expects true/false, got {raw!r}.")
    elif kind == "int":
        try:
            parsed = int(text)
        except ValueError as exc:
            raise ValueError(
                f"Setting {definition.key!r} expects an integer, got {raw!r}."
            ) from exc
    elif kind == "float":
        try:
            parsed = float(text)
        except ValueError as exc:
            raise ValueError(f"Setting {definition.key!r} expects a number, got {raw!r}.") from exc
    else:
        parsed = raw
    return validate_setting_value(definition, parsed)


def register_setting_definition(
    target: dict[str, Setting[Any]],
    setting: Any,
    errors: list[Exception],
    *,
    allow_overwrite: bool = False,
) -> None:
    """Validate and insert ``setting`` into ``target``, appending errors."""
    if not isinstance(setting, Setting):
        errors.append(
            TypeError(f"Expected a karu.settings.Setting instance, got {type(setting).__name__}.")
        )
        return
    if not allow_overwrite and setting.key in target:
        errors.append(ValueError(f"Duplicate setting key: {setting.key!r}."))
        return
    target[setting.key] = setting


@runtime_checkable
class SettingStore(Protocol):
    """Persistence backend for runtime setting overrides."""

    async def get(self, key: str) -> tuple[bool, Any]: ...

    async def get_all(self) -> dict[str, Any]: ...

    async def set(self, key: str, value: Any) -> None: ...

    async def delete(self, key: str) -> None: ...
