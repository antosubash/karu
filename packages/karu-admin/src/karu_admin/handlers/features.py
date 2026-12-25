"""The app's feature flags, and switching them for everyone."""

from __future__ import annotations

from typing import Any

from karu import require_app
from karu.errors import NotFoundError
from karu.feature import FeatureDefinition, FeatureManager, MemoryFeatureStore, Rollout
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from karu_admin.display import key_from, key_text, text_of
from karu_admin.history import remember
from karu_admin.pages import page
from karu_admin.privacy import without_secrets
from karu_admin.urls import address


async def index(_request: Request) -> Response:
    """List the flags that the app defines, with the ones that are switched here."""
    features = _manager()
    overrides = await features.overrides()
    rows = [
        {
            "name": name,
            "rule": _rule_text(name, definition),
            "switched": _value_text(name, overrides[name]) if name in overrides else "",
            "on_url": _address("store", name) if overrides.get(name) is not True else "",
            "off_url": _address("update", name) if overrides.get(name) is not False else "",
            "clear_url": _address("destroy", name) if name in overrides else "",
        }
        for name, definition in sorted(features.definitions_snapshot().items())
    ]
    in_memory = isinstance(features.store, MemoryFeatureStore)
    return await page("features/index", {"tool": "features", "rows": rows, "in_memory": in_memory})


async def store(request: Request) -> Response:
    """Turn a flag on for everyone."""
    name = _find(request)
    await _manager().override(name, True)
    await remember("feature.on", name)
    return _done(request, _("{flag} is on for everyone.", flag=name))


async def update(request: Request) -> Response:
    """Turn a flag off for everyone."""
    name = _find(request)
    await _manager().override(name, False)
    await remember("feature.off", name)
    return _done(request, _("{flag} is off for everyone.", flag=name))


async def destroy(request: Request) -> Response:
    """Let the app's rule decide again."""
    name = _find(request)
    await _manager().clear_override(name)
    await remember("feature.clear", name)
    return _done(request, _("The app's own rule decides about {flag} again.", flag=name))


def _done(request: Request, message: str) -> Response:
    request.session.flash("admin_status", message)
    return redirect(address("features.index"), status=303)


def _rule_text(name: str, definition: FeatureDefinition) -> str:
    match definition:
        case bool():
            return _value_text(name, definition)
        case Rollout():
            return _("On for {percent}%", percent=f"{definition.percent:g}")
        case _:
            return _("The app decides for each user")


def _value_text(name: str, value: Any) -> str:  # noqa: ANN401 - any JSON value
    if isinstance(value, bool):
        return _("On") if value else _("Off")
    # With the name, because a flag such as ``api_key`` says that its value is a secret.
    (shown,) = without_secrets({name: value}).values()
    return text_of(shown)


def _address(action: str, name: str) -> str:
    return address(f"features.{action}", key_text(name))


def _manager() -> FeatureManager:
    features = require_app("karu_admin").features
    if not features.defined_names():
        raise NotFoundError  # the app may not have the table either
    return features


def _find(request: Request) -> str:
    name = key_from(request.path_value("flag"))
    if name not in _manager().defined_names():
        raise NotFoundError
    return name
