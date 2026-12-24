"""Inertia v3 Page model and async protocol resolver."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from karu.inertia.live import LiveProp
from karu.inertia.props import (
    AlwaysProp,
    DeferProp,
    LazyProp,
    MergeProp,
    OnceProp,
    OptionalProp,
    ScrollProp,
    eval_prop_value,
    resolve_expires_ms,
)
from karu.inertia.props import preserve_big_integers as _stringify_big_ints

if TYPE_CHECKING:
    from karu.head.head import Head
    from karu.web.request import Request

__all__ = ["INERTIA_FLASH_KEY", "Page", "resolve_page_dict"]

INERTIA_FLASH_KEY = "_inertia_flash"


def split_csv_header(raw: str) -> set[str]:
    if not raw:
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _is_included_on_partial(key: str, only: set[str], excluded: set[str]) -> bool:
    if only and key not in only:
        return False
    return key not in excluded


def _extract_session_errors(request: Request, bag: str) -> dict[str, list[str]]:
    sess = getattr(request, "session", None)
    if sess is None:
        return {}
    errors_fn = getattr(sess, "errors", None)
    if not callable(errors_fn):
        return {}
    err_map = errors_fn(bag)
    return dict(err_map) if isinstance(err_map, Mapping) else {}


def _extract_default_and_named_errors(request: Request) -> dict[str, Any]:
    sess = getattr(request, "session", None)
    bags_fn = getattr(sess, "error_bags", None) if sess is not None else None
    if not callable(bags_fn):
        return _extract_session_errors(request, "default")
    all_bags = bags_fn()
    if not isinstance(all_bags, Mapping):
        return {}
    default_errors = dict(all_bags.get("default", ()))
    named_bags = {
        str(name): dict(err_map)
        for name, err_map in all_bags.items()
        if name != "default" and isinstance(err_map, Mapping) and err_map
    }
    if not named_bags:
        return default_errors
    if not default_errors:
        return named_bags
    if default_errors.keys() & named_bags.keys():
        return {"default": default_errors, **named_bags}
    return {**default_errors, **named_bags}


def _extract_session_flash(request: Request) -> dict[str, Any]:
    sess = getattr(request, "session", None)
    if sess is None:
        return {}
    raw = sess.get(INERTIA_FLASH_KEY) if callable(getattr(sess, "get", None)) else None
    if isinstance(raw, Mapping):
        return dict(raw)
    return {}


def _format_request_url(request: Request) -> str:
    qs = request.query_string
    return f"{request.path}?{qs}" if qs else request.path


@dataclass(slots=True)
class Page:
    """Inertia v3 page response descriptor with fluent copy helpers."""

    component: str
    props: dict[str, Any] = field(default_factory=dict)
    url: str | None = None
    version: str | None = None
    root_view: str | None = None
    view_data: dict[str, Any] = field(default_factory=dict)
    encrypt_history: bool | None = None
    clear_history: bool = False
    preserve_fragment: bool = False
    preserve_big_integers: bool = False
    without_ssr: bool = False
    status: int = 200
    flash: dict[str, Any] = field(default_factory=dict)
    head: Head | None = None

    def with_props(self, extra: Mapping[str, Any]) -> Page:
        merged = dict(self.props)
        merged.update(extra)
        return replace(self, props=merged)

    def with_view_data(self, extra: Mapping[str, Any]) -> Page:
        merged = dict(self.view_data)
        merged.update(extra)
        return replace(self, view_data=merged)

    def with_flash(self, key: str, value: Any) -> Page:
        merged = dict(self.flash)
        merged[key] = value
        return replace(self, flash=merged)

    def with_head(self, head: Head) -> Page:
        return replace(self, head=head)

    def with_status(self, status: int) -> Page:
        return replace(self, status=status)


def _is_cursor_paginator(val: Any) -> bool:
    return callable(getattr(val, "scroll_metadata", None)) and hasattr(val, "items")


async def resolve_page_dict(
    page: Page,
    request: Request,
    *,
    shared_props: Mapping[str, Any],
    default_version: str,
    default_encrypt_history: bool = False,
) -> dict[str, Any]:
    """Resolve an Inertia v3 page object honoring partial, deferred, merge, scroll, and once."""
    headers = request.headers
    partial_comp = headers.get("x-inertia-partial-component", "")
    is_partial = bool(partial_comp and partial_comp == page.component)
    only = split_csv_header(headers.get("x-inertia-partial-data", ""))
    excluded = split_csv_header(headers.get("x-inertia-partial-except", ""))
    reset = split_csv_header(headers.get("x-inertia-reset", ""))
    except_once = split_csv_header(headers.get("x-inertia-except-once-props", ""))
    error_bag = headers.get("x-inertia-error-bag", "").strip() or "default"
    merge_intent = headers.get("x-inertia-infinite-scroll-merge-intent", "").strip().lower()

    merged_raw: dict[str, Any] = dict(shared_props)
    merged_raw.update(page.props)

    resolved_props: dict[str, Any] = {}
    deferred_props: dict[str, list[str]] = {}
    merge_props: list[str] = []
    prepend_props: list[str] = []
    deep_merge_props: list[str] = []
    scroll_props: dict[str, dict[str, Any]] = {}
    once_props: dict[str, dict[str, Any]] = {}
    live_props: dict[str, dict[str, Any]] = {}

    for key, raw_val in merged_raw.items():
        if isinstance(raw_val, AlwaysProp):
            resolved_props[key] = await eval_prop_value(raw_val.value)
            continue

        if isinstance(raw_val, (LazyProp, OptionalProp)):
            if is_partial and key in only and key not in excluded:
                resolved_props[key] = await eval_prop_value(raw_val.fn)
            continue

        if isinstance(raw_val, DeferProp):
            if is_partial:
                if key in only and key not in excluded:
                    resolved_props[key] = await eval_prop_value(raw_val.fn)
            else:
                deferred_props.setdefault(raw_val.group, []).append(key)
            continue

        if isinstance(raw_val, OnceProp):
            once_key = raw_val.key or key
            explicitly_requested = is_partial and key in only and key not in excluded
            if is_partial and not _is_included_on_partial(key, only, excluded):
                continue
            if once_key in except_once and not (explicitly_requested or raw_val.fresh):
                once_props[once_key] = {"prop": key}
                continue
            resolved_props[key] = await eval_prop_value(raw_val.fn)
            entry: dict[str, Any] = {"prop": key}
            expires_ms = resolve_expires_ms(raw_val.expires)
            if expires_ms is not None:
                entry["expiresAt"] = expires_ms
            once_props[once_key] = entry
            continue

        if isinstance(raw_val, LiveProp):
            live_props[key] = {
                "channels": list(raw_val.channels),
                "event": raw_val.event,
                "throttleMs": raw_val.throttle_ms,
            }
            if not is_partial or _is_included_on_partial(key, only, excluded):
                resolved_props[key] = await eval_prop_value(raw_val.value)
            continue

        if is_partial and not _is_included_on_partial(key, only, excluded):
            continue

        if isinstance(raw_val, MergeProp):
            resolved_props[key] = await eval_prop_value(raw_val.value)
            if key not in reset:
                if raw_val.deep:
                    deep_merge_props.append(key)
                else:
                    merge_props.append(key)
            continue

        if isinstance(raw_val, ScrollProp):
            evaluated = await eval_prop_value(raw_val.value)
            is_paginator = _is_cursor_paginator(evaluated)
            if is_paginator:
                meta = evaluated.scroll_metadata(
                    raw_val.page_name,
                    current_cursor=raw_val.current_cursor,
                )
                scroll_props[key] = {
                    "pageName": meta.page_name,
                    "previousPage": meta.previous_page,
                    "nextPage": meta.next_page,
                    "currentPage": meta.current_page,
                    "reset": key in reset,
                }
                items = list(evaluated.items)
                resolved_props[key] = {raw_val.wrapper: items} if raw_val.wrapper else items
            else:
                resolved_props[key] = evaluated
                scroll_props[key] = {
                    "pageName": raw_val.page_name,
                    "previousPage": None,
                    "nextPage": None,
                    "currentPage": raw_val.current_cursor,
                    "reset": key in reset,
                }
            if key not in reset:
                has_wrapper = bool(raw_val.wrapper) and (
                    is_paginator
                    or (isinstance(evaluated, Mapping) and raw_val.wrapper in evaluated)
                )
                merge_target = f"{key}.{raw_val.wrapper}" if has_wrapper else key
                if merge_intent == "prepend":
                    prepend_props.append(merge_target)
                else:
                    merge_props.append(merge_target)
            continue

        # Explicitly preserve None -> JSON null.
        resolved_props[key] = await eval_prop_value(raw_val)

    if "errors" not in resolved_props:
        if error_bag != "default":
            bag_errors = _extract_session_errors(request, error_bag)
            resolved_props["errors"] = {error_bag: bag_errors} if bag_errors else {}
        else:
            resolved_props["errors"] = _extract_default_and_named_errors(request)

    if page.preserve_big_integers:
        resolved_props = _stringify_big_ints(resolved_props)

    flash_data = _extract_session_flash(request)
    if page.flash:
        flash_data.update(page.flash)

    payload: dict[str, Any] = {
        "component": page.component,
        "props": resolved_props,
        "url": page.url if page.url is not None else _format_request_url(request),
        "version": page.version if page.version is not None else default_version,
    }
    if deferred_props:
        payload["deferredProps"] = deferred_props
    if merge_props:
        payload["mergeProps"] = merge_props
    if prepend_props:
        payload["prependProps"] = prepend_props
    if deep_merge_props:
        payload["deepMergeProps"] = deep_merge_props
    if scroll_props:
        payload["scrollProps"] = scroll_props
    if once_props:
        payload["onceProps"] = once_props
    if live_props:
        payload["liveProps"] = live_props
    if flash_data:
        payload["flash"] = flash_data

    encrypt_hist = default_encrypt_history if page.encrypt_history is None else page.encrypt_history
    if encrypt_hist:
        payload["encryptHistory"] = True
    if page.clear_history:
        payload["clearHistory"] = True
    if page.preserve_fragment:
        payload["preserveFragment"] = True
    return payload
