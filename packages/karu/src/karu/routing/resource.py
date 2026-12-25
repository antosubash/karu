"""RESTful resource and singleton route registration with nested dot notation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from karu._internal.strings import simple_singularize

if TYPE_CHECKING:
    from karu.routing.router import Handler, Route, Router

__all__ = ["RESOURCE_ACTIONS", "register_resource", "register_singleton", "singularize"]

type _Verb = tuple[str, tuple[str, ...], str]

_RESOURCE_VERBS: tuple[_Verb, ...] = (
    ("index", ("GET", "HEAD"), ""),
    ("create", ("GET", "HEAD"), "/create"),
    ("store", ("POST",), ""),
    ("show", ("GET", "HEAD"), "/{param}"),
    ("edit", ("GET", "HEAD"), "/{param}/edit"),
    ("update", ("PUT", "PATCH"), "/{param}"),
    ("destroy", ("DELETE",), "/{param}"),
)

RESOURCE_ACTIONS = tuple(action for action, _, _ in _RESOURCE_VERBS)

_SINGLETON_VERBS: tuple[_Verb, ...] = (
    ("show", ("GET", "HEAD"), ""),
    ("create", ("GET", "HEAD"), "/create"),
    ("store", ("POST",), ""),
    ("edit", ("GET", "HEAD"), "/edit"),
    ("update", ("PUT", "PATCH"), ""),
    ("destroy", ("DELETE",), ""),
)


def singularize(segment: str) -> str:
    """Convert a simple plural English resource segment into a parameter name."""
    return simple_singularize(segment, normalize_segment=True)


def _resolve_handler(target: Any, action: str) -> Handler | None:
    if isinstance(target, Mapping):
        found = target.get(action)
        return found if callable(found) else None
    found = getattr(target, action, None)
    return found if callable(found) else None


def _resolve_action_middleware(
    middleware: Any,
    action: str,
) -> tuple[Any, ...]:
    if middleware is None:
        return ()
    if isinstance(middleware, Mapping):
        return (
            *_resolve_action_middleware(middleware.get("*"), action),
            *_resolve_action_middleware(middleware.get(action), action),
        )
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
    label: str,
    all_actions: Sequence[str],
    only: Sequence[str] | None,
    except_: Sequence[str] | None,
) -> list[str]:
    if only is not None and except_ is not None:
        raise ValueError(f"{label} takes only= or except_=, not both.")
    if only is not None:
        allowed = set(only)
        return [a for a in all_actions if a in allowed]
    blocked = set(except_ or ())
    return [a for a in all_actions if a not in blocked]


def _refuse_unknown(label: str, source: str, given: Iterable[str], known: Sequence[str]) -> None:
    """Raise for a name that would otherwise be passed over, such as a misspelled action."""
    if unknown := [name for name in given if name not in known]:
        raise ValueError(
            f"{label}: {source} names {', '.join(unknown)}, but it can only name "
            f"{', '.join(known)}."
        )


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


def _register_verbs(
    kind: str,
    verbs: Sequence[_Verb],
    router: Router,
    name: str,
    target: Any,
    *,
    only: Sequence[str] | None,
    except_: Sequence[str] | None,
    middleware: Sequence[Any] | Mapping[str, Any] | None,
    parameter: str | Mapping[str, str] | None,
) -> list[Route]:
    segments = [s.strip() for s in name.strip(".").split(".") if s.strip()]
    if not segments:
        raise ValueError(f"{kind} name must not be empty.")
    label = f"{kind} {name!r}"
    actions = [action for action, _, _ in verbs]
    _refuse_unknown(label, "only=", only or (), actions)
    _refuse_unknown(label, "except_=", except_ or (), actions)
    if isinstance(target, Mapping):
        _refuse_unknown(label, "the target", target, actions)
    if isinstance(middleware, Mapping):
        _refuse_unknown(label, "middleware=", middleware, ["*", *actions])
    if isinstance(parameter, Mapping):
        _refuse_unknown(label, "parameter=", parameter, segments)
    base_uri = _build_nested_base(segments, parameter)
    leaf_param = _param_for_segment(segments[-1], parameter, is_leaf=True)
    selected = _select_actions(label, actions, only, except_)
    found = {action: _resolve_handler(target, action) for action in selected}
    if missing := [action for action, handler in found.items() if handler is None]:
        raise ValueError(
            f"{label} has no handler for {', '.join(missing)}. Add them, or list the actions "
            "it has with only= (or the ones it leaves out with except_=)."
        )
    handlers = {action: handler for action, handler in found.items() if handler is not None}
    created: list[Route] = []

    for action, methods, suffix in verbs:
        if action not in handlers:
            continue
        uri = base_uri + suffix.replace("{param}", "{" + leaf_param + "}")
        route = router.match(methods, uri, handlers[action]).name(f"{'.'.join(segments)}.{action}")
        created.append(route.middleware(*_resolve_action_middleware(middleware, action)))
    return created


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
    return _register_verbs(
        "Resource",
        _RESOURCE_VERBS,
        router,
        name,
        target,
        only=only,
        except_=except_,
        middleware=middleware,
        parameter=parameter,
    )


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
    return _register_verbs(
        "Singleton",
        _SINGLETON_VERBS,
        router,
        name,
        target,
        only=only,
        except_=except_,
        middleware=middleware,
        parameter=parameter,
    )
