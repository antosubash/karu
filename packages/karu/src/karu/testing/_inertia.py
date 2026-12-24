"""Fluent AssertableInertia test helper supporting both HTML and XHR Inertia responses."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Self

import httpx2

from karu._internal.json import decode_json
from karu.testing._json_paths import JsonPath, resolve_path

__all__ = ["AssertableInertia", "extract_inertia_page"]

_MISSING: Any = object()
_SCRIPT_PAGE_RE = re.compile(
    r"<script\b(?=[^>]*\bdata-page=[\"']app[\"'])(?=[^>]*\btype=[\"']application/json[\"'])[^>]*>"
    r"(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_LEGACY_DATA_PAGE_RE = re.compile(r"\bdata-page=[\"']([^\"']+)[\"']", re.IGNORECASE)


def _resolve_path(data: Any, path: JsonPath) -> Any:
    return resolve_path(data, path, label="Inertia prop path")


def _has_path(data: Any, path: JsonPath) -> bool:
    try:
        _resolve_path(data, path)
        return True
    except AssertionError:
        return False


def extract_inertia_page(response: httpx2.Response) -> dict[str, Any]:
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
        "Response does not contain an Inertia JSON payload or <script data-page='app'> block "
        f"(status {response.status_code}{_response_context(response)})."
    )


def _response_context(response: httpx2.Response) -> str:
    hdrs = response.headers
    parts = [
        f"{name}: {hdrs[name]}"
        for name in ("Location", "X-Inertia-Location", "X-Karu-Reason", "Content-Type")
        if name in hdrs
    ]
    if response.status_code == 409 and "X-Inertia-Location" in hdrs:
        parts.append(
            "hint: 409 = asset version mismatch; send client.inertia_headers() or use "
            "client.inertia().get(...)"
        )
    body = response.text[:200]
    if body:
        parts.append(f"body: {body!r}")
    return "; " + "; ".join(parts) if parts else ""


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
            raise AssertionError(
                f"Expected Inertia component {name!r}, got {actual!r} "
                f"(url={self._page.get('url')!r}, props={sorted(self.props.keys())})."
            )
        return self

    def has(self, path: JsonPath, count: int | None = None) -> Self:
        value = _resolve_path(self.props, path)
        if count is not None:
            self.count(path, count)
        elif value is _MISSING:
            raise AssertionError(f"Inertia prop {path!r} is missing.")
        return self

    def missing(self, path: JsonPath) -> Self:
        if _has_path(self.props, path):
            raise AssertionError(f"Expected Inertia prop {path!r} to be missing, but it exists.")
        return self

    def where(self, path: JsonPath, expected: Any) -> Self:
        actual = _resolve_path(self.props, path)
        if callable(expected):
            if not expected(actual):
                raise AssertionError(
                    f"Inertia prop predicate failed at {path!r} for value {actual!r}."
                )
            return self
        if actual != expected:
            raise AssertionError(
                f"Expected Inertia prop {path!r} == {expected!r}, got {actual!r} "
                f"(component={self._page.get('component')!r})."
            )
        return self

    def count(self, path: JsonPath, expected: int) -> Self:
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

    def has_live(
        self,
        key: str,
        *,
        channel: str | None = None,
        event: str | None = None,
    ) -> Self:
        live = self._page.get("liveProps")
        if not isinstance(live, Mapping) or key not in live:
            raise AssertionError(f"Expected live prop {key!r} in liveProps; got {live!r}.")
        entry = live[key]
        if not isinstance(entry, Mapping):
            raise AssertionError(f"Expected mapping for liveProps[{key!r}]; got {entry!r}.")
        if channel is not None:
            channels = entry.get("channels", ())
            if (
                isinstance(channels, (str, bytes, bytearray))
                or not isinstance(channels, Sequence)
                or channel not in channels
            ):
                raise AssertionError(
                    f"Expected live prop {key!r} on channel {channel!r}; got {channels!r}."
                )
        if event is not None and entry.get("event") != event:
            raise AssertionError(
                f"Expected live prop {key!r} event {event!r}; got {entry.get('event')!r}."
            )
        return self

    def encrypted_history(self, flag: bool = True) -> Self:
        actual = bool(self._page.get("encryptHistory", False))
        if actual != flag:
            raise AssertionError(f"Expected Inertia encryptHistory={flag!r}, got {actual!r}.")
        return self

    def etc(self) -> Self:
        return self
