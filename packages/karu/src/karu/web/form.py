"""Multipart/urlencoded form parsing and dot-path input lookup helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from starlette.datastructures import FormData, Headers, UploadFile
from starlette.formparsers import FormParser, MultiPartException, MultiPartParser

from karu._internal.errors import BadRequestError, PayloadTooLargeError
from karu._internal.hostpattern import matches_wildcard
from karu.web.body import BoundedReceive, Limits
from karu.web.input import InputTransform, apply_transforms

__all__ = [
    "coerce_raw_bytes",
    "extract_hostname",
    "lookup_dot",
    "match_path_patterns",
    "multidict_to_dict",
    "parse_form_data",
    "parse_path_int",
]


def coerce_raw_bytes(value: Any, default: str) -> bytes:
    """Normalize an ASGI raw_path or query_string value into bytes."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return str(default if value is None else value).encode("latin-1")


def match_path_patterns(path: str, patterns: Sequence[str]) -> bool:
    """Return True when normalized path matches any wildcard pattern."""
    current = path.lstrip("/")
    for pattern in patterns:
        normalized = pattern.strip().lstrip("/")
        if len(normalized) > 1:
            normalized = normalized.rstrip("/")
        if (normalized == "" and current == "") or (
            normalized != "" and matches_wildcard(current, normalized)
        ):
            return True
    return False


def parse_path_int(params: Mapping[str, str], name: str) -> int:
    """Parse a named route parameter as an integer."""
    raw = params.get(name)
    if raw is None:
        raise KeyError(f"Missing route parameter {name!r}.")
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Route parameter {name!r} is not a valid integer: {raw!r}.") from exc


def extract_hostname(host: str) -> str:
    """Strip port from host while preserving bracketed IPv6 literals."""
    if host.startswith("["):
        close = host.find("]")
        return host[: close + 1] if close != -1 else host
    name, sep, rest = host.rpartition(":")
    if sep and name and rest.isdigit():
        return name
    return host


def lookup_dot(data: Mapping[str, Any], key: str, default: Any) -> Any:
    """Read key from data directly or via dot-separated nested dict/list path."""
    if key in data:
        return data[key]
    current: Any = data
    for segment in key.split("."):
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            idx = int(segment)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                return default
        else:
            return default
    return current


def multidict_to_dict(
    items: list[tuple[str, Any]],
    transforms: Sequence[InputTransform],
) -> dict[str, Any]:
    """Collapse multi-item query/form pairs into a dict, transforming string values."""
    grouped: dict[str, list[Any]] = {}
    for key, val in items:
        if isinstance(val, str) and transforms:
            val = apply_transforms(val, transforms, key)
        grouped.setdefault(key, []).append(val)
    return {k: vals[0] if len(vals) == 1 else vals for k, vals in grouped.items()}


async def parse_form_data(
    headers: Headers,
    receive: BoundedReceive,
    content_type: str,
    limits: Limits,
    transforms: Sequence[InputTransform],
) -> FormData:
    """Parse urlencoded or multipart form data over BoundedReceive with lazy transforms."""
    cap = receive.max_bytes
    try:
        if content_type == "multipart/form-data":
            parser = MultiPartParser(
                headers,
                receive.iter_chunks(),
                max_files=limits.max_files,
                max_fields=limits.max_fields,
                max_part_size=cap,
            )
            raw_form = await parser.parse()
        elif content_type == "application/x-www-form-urlencoded":
            form_parser = FormParser(
                headers,
                receive.iter_chunks(),
                max_fields=limits.max_fields,
                max_part_size=cap,
            )
            raw_form = await form_parser.parse()
        else:
            return FormData()
    except MultiPartException as exc:
        msg = str(exc)
        if "size" in msg.lower():
            raise PayloadTooLargeError(msg) from exc
        raise BadRequestError(msg) from exc

    if not transforms:
        return raw_form
    transformed: list[tuple[str, str | UploadFile]] = [
        (k, apply_transforms(v, transforms, k) if isinstance(v, str) else v)
        for k, v in raw_form.multi_items()
    ]
    return FormData(transformed)
