"""Inertia v3 Page model and async protocol resolver."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from karu._internal.json import prepare_for_json
from karu.auth.via import user
from karu.dates import now as karu_now
from karu.inertia.live import LiveProp
from karu.inertia.props import (
    AlwaysProp,
    DeferProp,
    MergeProp,
    OnceProp,
    OptionalProp,
    ScrollProp,
    eval_prop_value,
    resolve_expires_ms,
)
from karu.inertia.props import preserve_big_integers as _stringify_big_ints
from karu.reverb.access import current_user_key
from karu.session.session import HISTORY_OWNER_KEY

if TYPE_CHECKING:
    from karu.head.head import Head
    from karu.web.request import Request

__all__ = ["INERTIA_FLASH_KEY", "Page", "relative_url", "resolve_page_dict"]

INERTIA_FLASH_KEY = "_inertia_flash"
_GUEST = "guest"  # whose pages, when nobody is signed in
_REPEAT_SECONDS = 30.0
# Visitors choose the paths, and checking one takes time that grows with the square of its depth.
_MAX_PATH_DEPTH = 32


def _by_first_key(paths: list[list[str]]) -> dict[str, list[list[str]]]:
    """Group ``paths`` by their first key, each without it."""
    groups: dict[str, list[list[str]]] = {}
    for first, *rest in paths:
        groups.setdefault(first, []).append(rest)
    return groups


def _without_paths(data: Any, paths: list[list[str]]) -> Any:
    """Return plain JSON ``data`` without the values at ``paths``."""
    if not isinstance(data, dict):
        return data
    groups = _by_first_key(paths)
    return {
        key: _without_paths(value, groups[key]) if key in groups else value
        for key, value in data.items()
        if [] not in groups.get(key, ())
    }


def _at_paths(data: dict[str, Any], paths: list[list[str]]) -> dict[str, Any]:
    """Return only the parts of plain JSON ``data`` at ``paths``.

    A path into a list finds nothing: the client can only replace a list as a whole. An object in
    which nothing is found is left out, or a client without it would take it for an empty one.
    """
    found: dict[str, Any] = {}
    groups = _by_first_key(paths)
    for key, value in data.items():
        below = groups.get(key)
        if below is None:
            continue
        if [] in below or value == {} or not isinstance(value, dict | list):
            found[key] = value
        elif isinstance(value, dict) and (part := _at_paths(value, below)):
            found[key] = part
    return found


def _inside(key: str, paths: set[str]) -> list[str]:
    """Return the dotted ``paths`` that lead to a part of the prop ``key``."""
    return [path for path in paths if path.startswith(f"{key}.")]


def _covers(paths: set[str], path: str) -> bool:
    """Whether ``paths`` name ``path`` or something that holds it."""
    parts = path.split(".")
    return any(".".join(parts[:end]) in paths for end in range(1, len(parts) + 1))


def split_csv_header(raw: str) -> set[str]:
    return {item.strip() for item in raw.split(",") if item.strip()}


def _split_paths_header(raw: str) -> set[str]:
    return {path for path in split_csv_header(raw) if path.count(".") < _MAX_PATH_DEPTH}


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


def _take_session_flash(request: Request) -> dict[str, Any]:
    """Return the flashed values and forget them, because this page is the one that shows them."""
    sess = request.session
    if sess is None:
        return {}
    flashed = sess.pull(INERTIA_FLASH_KEY)
    return dict(flashed) if isinstance(flashed, Mapping) else {}


def _shows_private_page(request: Request) -> bool:
    """Whether the page is for a signed-in user, in a browser that can encrypt its history.

    Browsers have no encryption on plain http, except for ``localhost``, and Inertia's client
    stops navigating when it can't encrypt. They send ``Sec-Fetch-Site`` only where they have it,
    which also tells about https that ends at a proxy.
    """
    return user() is not None and (request.is_secure or "sec-fetch-site" in request.headers)


def _clears_history(request: Request) -> bool:
    """Whether the pages in the browser's history are someone else's, or of a session that is gone.

    The session keeps whose they are. So a logout, another login, an expired session and a deleted
    account all count, whatever ended the login.
    """
    sess = request.session
    if sess is None:
        return False
    current = current_user_key() if user() is not None else _GUEST
    known = sess.get(HISTORY_OWNER_KEY)
    now = karu_now().timestamp()
    if known is not None:
        if current == _GUEST and sess.user_id is not None:
            return False  # signed in, but nothing on this route asked who it is
        if known["user"] == current:
            # The client ignores a page when the visitor has clicked on meanwhile: tell it again.
            return current == _GUEST and now - known["since"] < _REPEAT_SECONDS
    headers = request.headers
    prefetch = "prefetch" in f"{headers.get('purpose', '')} {headers.get('sec-purpose', '')}"
    partial = "x-inertia-partial-component" in headers
    if not prefetch and not partial and request.method == "GET":  # else the client may drop it
        sess.put(HISTORY_OWNER_KEY, {"user": current, "since": now})
    return True


def relative_url(request: Request) -> str:
    """Return the path and query of ``request``, as the client knows the page."""
    # Percent-encoded, as the browser sent it. Two leading slashes would name another host.
    path = "/" + request.raw_path.decode("latin-1").lstrip("/")
    return f"{path}?{request.query_string}" if request.query_string else path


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


class _PropResolver:
    """Evaluates the props one request needs and collects what the client must know about them."""

    def __init__(self, request: Request, component: str) -> None:
        headers = request.headers
        self.partial = headers.get("x-inertia-partial-component", "") == component
        self.excluded = _split_paths_header(headers.get("x-inertia-partial-except", ""))
        self.reset = _split_paths_header(headers.get("x-inertia-reset", ""))
        # The client also asks for the paths it resets, but doesn't merge them into the prop it
        # has, so those need the whole prop.
        partial_data = headers.get("x-inertia-partial-data", "")
        asked = _split_paths_header(partial_data)
        only = {path.split(".")[0] if path in self.reset else path for path in asked}
        self.only = {path for path in only if not _covers(self.excluded, path)}
        self.names_props = bool(split_csv_header(partial_data))
        self.held_once_keys = split_csv_header(headers.get("x-inertia-except-once-props", ""))
        intent = headers.get("x-inertia-infinite-scroll-merge-intent", "").strip().lower()
        self.prepend = intent == "prepend"

        self.props: dict[str, Any] = {}
        self.deferred_props: dict[str, list[str]] = {}
        self.merge_props: list[str] = []
        self.prepend_props: list[str] = []
        self.deep_merge_props: list[str] = []
        self.scroll_props: dict[str, dict[str, Any]] = {}
        self.once_props: dict[str, dict[str, Any]] = {}
        self.live_props: dict[str, dict[str, Any]] = {}

    def _wants(self, key: str) -> bool:
        """Whether this visit asks for ``key``, or, as with ``auth.notes``, for a part of it."""
        return self._wants_all(key) or bool(_inside(key, self.only))

    def _wants_all(self, path: str) -> bool:
        """Whether this visit asks for everything at ``path``, less any exclusions inside it."""
        if not self.partial:
            return True
        asked = not self.names_props or _covers(self.only, path)
        return asked and not _covers(self.excluded, path)

    def _resets(self, key: str) -> bool:
        """Whether the client drops the items it has at ``key``, or at a path inside it."""
        return key in self.reset or bool(_inside(key, self.reset))

    async def add(self, key: str, raw: Any) -> None:
        """Resolve one prop into ``props`` and the metadata the client needs for it."""
        await self._resolve(key, raw)
        if not self.partial or key not in self.props:
            return
        # Sent whole. The client may hold a once prop's value for another key than the server
        # thinks, and must not merge a part into it.
        if isinstance(raw, AlwaysProp | OnceProp):
            return
        excluded = _inside(key, self.excluded)
        if self._wants_all(key) and not excluded:
            return
        data = {key: prepare_for_json(self.props.pop(key))}
        if not self._wants_all(key):
            data = _at_paths(data, [path.split(".") for path in self.only])
        data = _without_paths(data, [path.split(".") for path in excluded])
        self.props |= data

    async def _resolve(self, key: str, raw: Any) -> None:
        if isinstance(raw, LiveProp):
            self.live_props[key] = raw.metadata()
        if not isinstance(raw, AlwaysProp) and not self._wants(key):
            return

        match raw:
            case OptionalProp():
                if self.partial:
                    self.props[key] = await eval_prop_value(raw.fn)
            case DeferProp():
                if self.partial:
                    self.props[key] = await eval_prop_value(raw.fn)
                else:
                    self.deferred_props.setdefault(raw.group, []).append(key)
            case OnceProp():
                await self._add_once(key, raw)
            case MergeProp():
                self.props[key] = await eval_prop_value(raw.value)
                # A requested path inside the prop replaces what the client has there.
                if self._wants_all(key) and not self._resets(key):
                    (self.deep_merge_props if raw.deep else self.merge_props).append(key)
            case ScrollProp():
                await self._add_scroll(key, raw)
            case AlwaysProp() | LiveProp():
                self.props[key] = await eval_prop_value(raw.value)
            case _:
                self.props[key] = await eval_prop_value(raw)

    async def _add_once(self, key: str, prop: OnceProp) -> None:
        once_key = prop.key or key
        entry: dict[str, Any] = {"prop": key}
        self.once_props[once_key] = entry
        named = self.partial and self.names_props
        if once_key in self.held_once_keys and not (named or prop.fresh):
            return  # the client fills in the value and expiry it already has
        self.props[key] = await eval_prop_value(prop.fn)
        expires_ms = resolve_expires_ms(prop.expires)
        if expires_ms is not None:
            entry["expiresAt"] = expires_ms

    async def _add_scroll(self, key: str, prop: ScrollProp) -> None:
        target = f"{key}.{prop.wrapper}" if prop.wrapper else key
        if not self._wants_all(target):
            return  # the prop holds nothing but its items
        page = await eval_prop_value(prop.value)
        if not callable(getattr(page, "scroll_metadata", None)):
            raise TypeError(
                f"inertia.scroll() prop {key!r} is a {type(page).__name__}, which has no pages: "
                "pass a paginator, such as the result of a query's cursor_paginate()."
            )
        options: dict[str, str] = {}
        if prop.page_name is not None:
            options["page_name"] = prop.page_name
        if prop.current_cursor is not None:
            options["current_cursor"] = prop.current_cursor
        meta = page.scroll_metadata(**options)
        reset = self._resets(key)
        self.scroll_props[key] = {
            "pageName": meta.page_name,
            "previousPage": meta.previous_page,
            "nextPage": meta.next_page,
            "currentPage": meta.current_page,
            "reset": reset,
        }
        items = list(page.items)
        self.props[key] = {prop.wrapper: items} if prop.wrapper else items
        if not reset:
            (self.prepend_props if self.prepend else self.merge_props).append(target)

    def metadata(self) -> dict[str, Any]:
        """The page object's non-empty prop metadata, under the names the client reads."""
        fields = {
            "deferredProps": self.deferred_props,
            "mergeProps": self.merge_props,
            "prependProps": self.prepend_props,
            "deepMergeProps": self.deep_merge_props,
            "scrollProps": self.scroll_props,
            "onceProps": self.once_props,
            "liveProps": self.live_props,
        }
        return {name: value for name, value in fields.items() if value}


async def resolve_page_dict(
    page: Page,
    request: Request,
    *,
    shared_props: Mapping[str, Any],
    default_version: str,
    default_encrypt_history: bool | None = None,
) -> dict[str, Any]:
    """Resolve an Inertia v3 page object honoring partial, deferred, merge, scroll, and once."""
    resolver = _PropResolver(request, page.component)
    for key, raw in {**shared_props, **page.props}.items():
        await resolver.add(key, raw)

    props = resolver.props
    if "errors" not in props:
        error_bag = request.headers.get("x-inertia-error-bag", "").strip() or "default"
        if error_bag != "default":
            bag_errors = _extract_session_errors(request, error_bag)
            props["errors"] = {error_bag: bag_errors} if bag_errors else {}
        else:
            props["errors"] = _extract_default_and_named_errors(request)

    flash_data = {**_take_session_flash(request), **page.flash}
    if page.preserve_big_integers:
        props = _stringify_big_ints(props)
        flash_data = _stringify_big_ints(flash_data)

    payload: dict[str, Any] = {
        "component": page.component,
        "props": props,
        "url": page.url if page.url is not None else relative_url(request),
        "version": page.version if page.version is not None else default_version,
        **resolver.metadata(),
    }
    if flash_data:
        payload["flash"] = flash_data

    encrypt = default_encrypt_history if page.encrypt_history is None else page.encrypt_history
    if _shows_private_page(request) if encrypt is None else encrypt:
        payload["encryptHistory"] = True
    if _clears_history(request) or page.clear_history:
        payload["clearHistory"] = True
    if page.preserve_fragment:
        payload["preserveFragment"] = True
    return payload
