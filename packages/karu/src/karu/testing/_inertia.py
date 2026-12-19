"""Fluent AssertableInertia test helper supporting both HTML and XHR Inertia responses."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Self

import httpx

from karu._internal.json import decode_json

__all__ = ["AssertableInertia", "extract_inertia_page"]

_MISSING: Any = object()
_SCRIPT_PAGE_RE = re.compile(
    r"<script\b(?=[^>]*\bdata-page=[\"']app[\"'])(?=[^>]*\btype=[\"']application/json[\"'])[^>]*>"
    r"(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_LEGACY_DATA_PAGE_RE = re.compile(r"\bdata-page=[\"']([^\"']+)[\"']", re.IGNORECASE)


def _resolve_path(data: Any, path: str) -> Any:
    current = data
    for segment in path.split("."):
        if isinstance(current, Mapping):
            if segment not in current:
                raise AssertionError(
                    f"Inertia prop path {path!r} missing key {segment!r}; "
                    f"available={sorted(current.keys())}."
                )
            current = current[segment]
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            try:
                idx = int(segment)
            except ValueError as exc:
                raise AssertionError(
                    f"Inertia prop path {path!r} expected integer index, got {segment!r}."
                ) from exc
            try:
                current = current[idx]
            except IndexError as exc:
                raise AssertionError(
                    f"Inertia prop path {path!r} index {idx} out of range (len={len(current)})."
                ) from exc
        else:
            type_name = type(current).__name__
            raise AssertionError(
                f"Inertia prop path {path!r} cannot traverse {segment!r} on {type_name}."
            )
    return current


def _has_path(data: Any, path: str) -> bool:
    try:
        _resolve_path(data, path)
        return True
    except AssertionError:
        return False


def extract_inertia_page(response: httpx.Response) -> dict[str, Any]:
    """Extract the Inertia page dict from either an X-Inertia JSON or initial HTML response."""
    ctype = response.headers.get("content-type", "").lower()
    if response.headers.get("x-inertia", "").lower() == "true" and "json" in ctype:
        decoded = decode_json(response.content)
        if not isinstance(decoded, dict):
            raise AssertionError(f"Expected JSON object for Inertia response, got {decoded!r}.")
        return decoded

    body = response.text
    script_match = _SCRIPT_PAGE_RE.search(body)
    if script_match is not None:
        raw_json = script_match.group(1).strip()
        decoded = decode_json(raw_json)
        if not isinstance(decoded, dict):
            raise AssertionError(f"Expected JSON object in Inertia script tag, got {decoded!r}.")
        return decoded

    attr_match = _LEGACY_DATA_PAGE_RE.search(body)
    if attr_match is not None:
        raw_attr = html.unescape(attr_match.group(1))
        decoded = decode_json(raw_attr)
        if isinstance(decoded, dict):
            return decoded

    raise AssertionError(
        "Response does not contain an Inertia JSON payload or <script data-page='app'> block."
    )


class AssertableInertia:
    """Fluent assertions over a decoded Inertia v3 page object."""

    __test__ = False

    def __init__(self, page: Mapping[str, Any]) -> None:
        self._page: dict[str, Any] = dict(page)

    @property
    def page(self) -> dict[str, Any]:
        return self._page

    @property
    def props(self) -> Mapping[str, Any]:
        raw = self._page.get("props")
        return raw if isinstance(raw, Mapping) else {}

    def component(self, name: str) -> Self:
        actual = self._page.get("component")
        if actual != name:
            raise AssertionError(f"Expected Inertia component {name!r}, got {actual!r}.")
        return self

    def has(self, path: str, count: int | None = None) -> Self:
        value = _resolve_path(self.props, path)
        if count is not None:
            self.count(path, count)
        elif value is _MISSING:
            raise AssertionError(f"Inertia prop {path!r} is missing.")
        return self

    def missing(self, path: str) -> Self:
        if _has_path(self.props, path):
            raise AssertionError(f"Expected Inertia prop {path!r} to be missing, but it exists.")
        return self

    def where(self, path: str, expected: Any) -> Self:
        actual = _resolve_path(self.props, path)
        if callable(expected):
            if not expected(actual):
                raise AssertionError(
                    f"Inertia prop predicate failed at {path!r} for value {actual!r}."
                )
            return self
        if actual != expected:
            raise AssertionError(f"Expected Inertia prop {path!r} == {expected!r}, got {actual!r}.")
        return self

    def count(self, path: str, expected: int) -> Self:
        value = _resolve_path(self.props, path)
        if not isinstance(value, (Mapping, Sequence)) or isinstance(value, (str, bytes, bytearray)):
            raise AssertionError(
                f"Expected collection at Inertia prop {path!r}, got {type(value).__name__}."
            )
        actual = len(value)
        if actual != expected:
            raise AssertionError(f"Expected Inertia count {expected} at {path!r}, got {actual}.")
        return self

    def flash(self, key: str, expected: Any = _MISSING) -> Self:
        flash_map = self._page.get("flash")
        if not isinstance(flash_map, Mapping) or key not in flash_map:
            raise AssertionError(f"Expected Inertia flash key {key!r}; flash={flash_map!r}.")
        if expected is not _MISSING and flash_map[key] != expected:
            raise AssertionError(
                f"Expected Inertia flash[{key!r}] == {expected!r}, got {flash_map[key]!r}."
            )
        return self

    def has_deferred(self, key: str, group: str | None = None) -> Self:
        deferred = self._page.get("deferredProps")
        if not isinstance(deferred, Mapping):
            raise AssertionError(f"Expected deferredProps on Inertia page; got {deferred!r}.")
        if group is not None:
            items = deferred.get(group, ())
            if key not in items:
                raise AssertionError(
                    f"Expected deferred prop {key!r} in group {group!r}; got {deferred!r}."
                )
            return self
        if not any(key in items for items in deferred.values() if isinstance(items, Sequence)):
            raise AssertionError(f"Expected deferred prop {key!r} in {deferred!r}.")
        return self

    def has_merged(self, key: str) -> Self:
        merged = set(self._page.get("mergeProps", ())) | set(self._page.get("deepMergeProps", ()))
        if key not in merged:
            raise AssertionError(f"Expected prop {key!r} in mergeProps/deepMergeProps: {merged!r}.")
        return self

    def encrypted_history(self, flag: bool = True) -> Self:
        actual = bool(self._page.get("encryptHistory", False))
        if actual != flag:
            raise AssertionError(f"Expected Inertia encryptHistory={flag!r}, got {actual!r}.")
        return self

    def etc(self) -> Self:
        return self
