"""RESTful resource and singleton route registration with nested dot notation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from karu.routing.router import Handler, Route, Router

__all__ = ["register_resource", "register_singleton", "singularize"]

_RESOURCE_VERBS: tuple[tuple[str, tuple[str, ...], str, bool], ...] = (
    ("index", ("GET", "HEAD"), "", False),
    ("create", ("GET", "HEAD"), "/create", False),
    ("store", ("POST",), "", False),
    ("show", ("GET", "HEAD"), "/{param}", True),
    ("edit", ("GET", "HEAD"), "/{param}/edit", True),
    ("update", ("PUT", "PATCH"), "/{param}", True),
    ("destroy", ("DELETE",), "/{param}", True),
)

_SINGLETON_VERBS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("show", ("GET", "HEAD"), ""),
    ("create", ("GET", "HEAD"), "/create"),
    ("store", ("POST",), ""),
    ("edit", ("GET", "HEAD"), "/edit"),
    ("update", ("PUT", "PATCH"), ""),
    ("destroy", ("DELETE",), ""),
)


def singularize(segment: str) -> str:
    """Convert a simple plural English resource segment into a parameter name."""
    cleaned = segment.strip().replace("-", "_")
    if len(cleaned) <= 2:
        return cleaned
    if cleaned.endswith("ies") and len(cleaned) > 3:
        return cleaned[:-3] + "y"
    if cleaned.endswith(("ses", "xes", "zes", "ches", "shes")):
        return cleaned[:-2]
    if cleaned.endswith("s") and not cleaned.endswith("ss"):
        return cleaned[:-1]
    return cleaned


def _resolve_handler(target: Any, action: str) -> Handler | None:
    if isinstance(target, Mapping):
        found = target.get(action)
        return found if callable(found) else None
    found = getattr(target, action, None)
    return found if callable(found) else None


def _resolve_action_middleware(
    middleware: Sequence[Any] | Mapping[str, Any] | None,
    action: str,
) -> tuple[Any, ...]:
    if middleware is None:
        return ()
    if isinstance(middleware, Mapping):
        shared = middleware.get("*", ())
        specific = middleware.get(action, ())
        shared_seq = (
            tuple(shared)
            if isinstance(shared, (list, tuple))
            else ((shared,) if shared is not None else ())
        )
        spec_seq = (
            tuple(specific)
            if isinstance(specific, (list, tuple))
            else ((specific,) if specific is not None else ())
        )
        return (*shared_seq, *spec_seq)
    if isinstance(middleware, (list, tuple)):
        return tuple(middleware)
    return (middleware,)


def _param_for_segment(
    segment: str,
    parameter: str | Mapping[str, str] | None,
    *,
    is_leaf: bool,
) -> str:
    if isinstance(parameter, Mapping) and segment in parameter:
        return parameter[segment]
    if isinstance(parameter, str) and is_leaf:
        return parameter
    return singularize(segment)


def _select_actions(
    all_actions: Sequence[str],
    only: Sequence[str] | None,
    except_: Sequence[str] | None,
) -> list[str]:
    if only is not None:
        allowed = set(only)
        return [a for a in all_actions if a in allowed]
    if except_ is not None:
        blocked = set(except_)
        return [a for a in all_actions if a not in blocked]
    return list(all_actions)


def _build_nested_base(
    segments: Sequence[str],
    parameter: str | Mapping[str, str] | None,
) -> str:
    parts: list[str] = []
    for idx, seg in enumerate(segments):
        parts.append(seg)
        if idx < len(segments) - 1:
            param = _param_for_segment(seg, parameter, is_leaf=False)
            parts.append("{" + param + "}")
    return "/" + "/".join(parts)


def register_resource(
    router: Router,
    name: str,
    target: Any,
    *,
    only: Sequence[str] | None = None,
    except_: Sequence[str] | None = None,
    middleware: Sequence[Any] | Mapping[str, Any] | None = None,
    parameter: str | Mapping[str, str] | None = None,
) -> list[Route]:
    """Register RESTful CRUD routes for a resource (supports nested 'posts.comments')."""
    segments = [s.strip() for s in name.strip(".").split(".") if s.strip()]
    if not segments:
        raise ValueError("Resource name must not be empty.")
    base_uri = _build_nested_base(segments, parameter)
    leaf_param = _param_for_segment(segments[-1], parameter, is_leaf=True)
    route_prefix = ".".join(segments)

    available_names = [entry[0] for entry in _RESOURCE_VERBS]
    selected = set(_select_actions(available_names, only, except_))
    explicit_only = only is not None
    created: list[Route] = []

    for action, methods, suffix, _needs_param in _RESOURCE_VERBS:
        if action not in selected:
            continue
        handler = _resolve_handler(target, action)
        if handler is None:
            if explicit_only:
                raise ValueError(f"Resource {name!r} is missing handler for action {action!r}.")
            continue
        uri = base_uri + suffix.format(param="{" + leaf_param + "}")
        route = router.match(methods, uri, handler).name(f"{route_prefix}.{action}")
        mw = _resolve_action_middleware(middleware, action)
        if mw:
            route.middleware(*mw)
        created.append(route)
    return created


def register_singleton(
    router: Router,
    name: str,
    target: Any,
    *,
    only: Sequence[str] | None = None,
    except_: Sequence[str] | None = None,
    middleware: Sequence[Any] | Mapping[str, Any] | None = None,
    parameter: str | Mapping[str, str] | None = None,
) -> list[Route]:
    """Register RESTful singleton routes (supports nested 'posts.meta')."""
    segments = [s.strip() for s in name.strip(".").split(".") if s.strip()]
    if not segments:
        raise ValueError("Singleton resource name must not be empty.")
    base_uri = _build_nested_base(segments, parameter)
    route_prefix = ".".join(segments)

    available_names = [entry[0] for entry in _SINGLETON_VERBS]
    selected = set(_select_actions(available_names, only, except_))
    explicit_only = only is not None
    created: list[Route] = []

    for action, methods, suffix in _SINGLETON_VERBS:
        if action not in selected:
            continue
        handler = _resolve_handler(target, action)
        if handler is None:
            if explicit_only:
                raise ValueError(f"Singleton {name!r} is missing handler for action {action!r}.")
            continue
        uri = base_uri + suffix
        route = router.match(methods, uri, handler).name(f"{route_prefix}.{action}")
        mw = _resolve_action_middleware(middleware, action)
        if mw:
            route.middleware(*mw)
        created.append(route)
    return created
