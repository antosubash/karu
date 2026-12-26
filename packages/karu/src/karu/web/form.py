"""Multipart/urlencoded form parsing and dot-path input lookup helpers."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any
from urllib.parse import quote

from starlette.datastructures import FormData, Headers, QueryParams, UploadFile
from starlette.formparsers import FormParser, MultiPartException, MultiPartParser

from karu._internal.errors import BadRequestError, NotFoundError, PayloadTooLargeError
from karu._internal.hostpattern import matches_wildcard
from karu._internal.json import decode_json
from karu.web._json_size import check_json_values
from karu.web._nested import as_index, dotted_paths, nest_pairs, split_key
from karu.web.body import BoundedReceive, Limits
from karu.web.input import InputTransform, apply_transforms, is_json_media_type

_RAW_PATH_SAFE = "/:@!$&'()*+,;=-._~"
_INT_RE = re.compile(r"-?[0-9]{1,19}")

__all__ = [
    "coerce_raw_bytes",
    "coerce_raw_path",
    "decode_request_json",
    "encode_raw_path",
    "extract_hostname",
    "form_uploads",
    "is_blank_file",
    "lookup_dot",
    "match_path_patterns",
    "merge_request_input",
    "multidict_to_dict",
    "parse_form_data",
    "parse_path_int",
    "parse_query_int",
    "report_request_error",
    "route_body_limit",
]


def route_body_limit(limits: Limits, content_type: str) -> int | None:
    """Select the upload or general body cap configured on route Limits."""
    return limits.uploads if content_type == "multipart/form-data" else limits.body


def encode_raw_path(path: str) -> bytes:
    """Percent-encode a Unicode ASGI path into ASCII raw_path bytes."""
    return quote(path, safe=_RAW_PATH_SAFE).encode("ascii")


def coerce_raw_bytes(value: Any, default: str) -> bytes:
    """Normalize an ASGI query_string value into bytes."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return str(default if value is None else value).encode("latin-1")


def coerce_raw_path(value: Any, path: str) -> bytes:
    """Normalize ASGI raw_path, falling back to percent-encoded path when omitted/empty."""
    if isinstance(value, (bytes, bytearray)) and value:
        return bytes(value)
    if isinstance(value, str) and value:
        return encode_raw_path(value)
    return encode_raw_path(path)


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
        value = int(raw)
        if not -(2**63) <= value < 2**63:  # no database column holds it
            raise ValueError(f"{name} is out of range.")
    except ValueError as exc:
        raise NotFoundError("Invalid route parameter '{name}'.", values={"name": name}) from exc
    return value


def parse_query_int(params: QueryParams, name: str, default: int | None) -> int | None:
    """Read a query parameter as a 64-bit integer, or ``default`` when it is absent or empty."""
    raw = params.get(name, "").strip()
    if not raw:
        return default
    value = int(raw) if _INT_RE.fullmatch(raw) else None
    if value is None or not -(2**63) <= value < 2**63:
        raise BadRequestError("The {name} parameter must be a whole number.", values={"name": name})
    return value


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


def _transformed(
    items: Sequence[tuple[str, Any]], transforms: Sequence[InputTransform]
) -> list[tuple[str, Any]]:
    """Apply the input transforms to string values, each under its dotted path."""
    if not transforms:
        return list(items)
    paths = dotted_paths(key for key, _ in items)
    return [
        (key, apply_transforms(value, transforms, path) if isinstance(value, str) else value)
        for (key, value), path in zip(items, paths, strict=True)
    ]


def multidict_to_dict(
    items: list[tuple[str, Any]],
    transforms: Sequence[InputTransform],
    limits: Limits | None = None,
) -> dict[str, Any]:
    """Collapse query or form pairs into a dict, transforming string values.

    A repeated key gives a list, and ``a[]``, ``a[0]`` and ``a[b]`` give lists and dicts.
    A file input that was left empty is left out.
    """
    limits = limits if limits is not None else Limits()
    return nest_pairs(
        _transformed(items, transforms),
        skip=is_blank_file,
        max_depth=limits.max_depth,
        max_keys=limits.max_fields,
        uncounted=UploadFile,  # the parser holds files to max_files
    )


def form_uploads(form: FormData, name: str) -> list[UploadFile]:
    """Return the files sent as ``name``, ``name[]`` or ``name[0]``, ``name[1]`` and so on."""
    found: list[tuple[int, UploadFile]] = []
    for key, value in form.multi_items():
        if not isinstance(value, UploadFile):
            continue
        if key == name:
            found.append((0, value))
            continue
        base, *rest = split_key(key)
        if base == name and len(rest) == 1:
            index = 0 if rest[0] == "" else as_index(rest[0])
            if index is not None:
                found.append((index, value))
    return [value for _, value in sorted(found, key=lambda entry: entry[0])]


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
        if "exceeded maximum size" in msg.lower():
            raise PayloadTooLargeError(msg) from exc
        raise BadRequestError(msg) from exc

    return FormData(_transformed(raw_form.multi_items(), transforms)) if transforms else raw_form


async def decode_request_json(
    read_body: Callable[[], Awaitable[bytes]],
    transforms: Sequence[InputTransform],
    limits: Limits,
) -> Any:
    """Read, decode, and transform a JSON request body."""
    raw = await read_body()
    if not raw:
        raise BadRequestError("Request body is empty.")
    check_json_values(raw, limits.max_values)
    try:
        parsed = decode_json(raw)
    except ValueError as exc:
        raise BadRequestError("Invalid JSON request body.") from exc
    return apply_transforms(parsed, transforms)


def is_blank_file(value: str | UploadFile) -> bool:
    """Whether a value is a file input left empty: browsers send a part without name or content."""
    return isinstance(value, UploadFile) and not value.filename and not value.size


async def merge_request_input(
    query_params: QueryParams,
    content_type: str,
    transforms: Sequence[InputTransform],
    load_json: Callable[[], Awaitable[Any]],
    load_form: Callable[[], Awaitable[FormData]],
    limits: Limits | None = None,
) -> dict[str, Any]:
    """Merge transformed query params with JSON or form request input."""
    merged = multidict_to_dict(list(query_params.multi_items()), transforms, limits)
    if is_json_media_type(content_type):
        payload = await load_json()
        if isinstance(payload, Mapping):
            merged.update(payload)
    elif content_type in ("multipart/form-data", "application/x-www-form-urlencoded"):
        form = await load_form()
        for key in form:
            merged.pop(split_key(key)[0], None)  # the form wins, also with an empty file input
        merged.update(multidict_to_dict(form.multi_items(), (), limits))
    return merged


async def report_request_error(app: Any, exc: BaseException, ctx: Mapping[str, Any]) -> None:
    """Forward an exception to the App's error reporter without masking request handling."""
    reporter = getattr(app, "error_reporter", None) if app is not None else None
    if reporter is not None and callable(getattr(reporter, "report", None)):
        with contextlib.suppress(Exception):
            await reporter.report(exc, **ctx)
