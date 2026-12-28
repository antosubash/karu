"""The app's runtime settings, editable without a restart."""

from __future__ import annotations

from typing import Any

from karu import require_app
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.settings import (
    MemorySettingsStore,
    Setting,
    SettingsManager,
    parse_setting_input,
)
from karu.web import Request, Response, redirect

from karu_admin.display import key_from, key_text, text_of
from karu_admin.history import remember
from karu_admin.pages import page
from karu_admin.urls import address


async def index(_request: Request) -> Response:
    """List the app's runtime settings, grouped for editing."""
    manager = _manager()
    overrides = await manager.overrides()
    groups: dict[str, list[dict[str, Any]]] = {}
    for key, defn in sorted(manager.definitions_snapshot().items()):
        current = overrides.get(key, defn.default)
        is_overridden = key in overrides
        groups.setdefault(defn.group, []).append(
            {
                "key": key,
                "label": defn.label,
                "description": defn.description,
                "kind": defn.kind,
                "secret": defn.secret,
                "value": "" if defn.secret else current,
                "has_value": bool(current),
                "default_text": _default_text(defn),
                "choices": list(defn.choices),
                "overridden": is_overridden,
                "save_url": _address("update", key),
                "reset_url": _address("destroy", key) if is_overridden else "",
            }
        )
    grouped = [
        {"name": name, "title": _group_title(name), "rows": rows} for name, rows in groups.items()
    ]
    in_memory = isinstance(manager.store, MemorySettingsStore)
    return await page(
        "settings/index",
        {"tool": "settings", "groups": grouped, "in_memory": in_memory},
    )


async def update(request: Request) -> Response:
    """Validate and save a runtime setting override."""
    manager = _manager()
    key, defn = _find(request, manager)
    form = await request.form()
    if defn.kind == "bool":
        raw_item = form.get("value", "false")
        raw = raw_item if isinstance(raw_item, str) else "false"
    else:
        raw_item = form.get("value", "")
        raw = raw_item if isinstance(raw_item, str) else ""
    try:
        parsed = parse_setting_input(defn, raw)
        await manager.set(key, parsed)
    except ValueError as exc:
        request.session.flash("admin_problem", str(exc))
        return redirect(address("settings.index"), status=303)
    await remember("setting.update", key)
    request.session.flash("admin_status", _("Saved {setting}.", setting=defn.label))
    return redirect(address("settings.index"), status=303)


async def destroy(request: Request) -> Response:
    """Reset a runtime setting back to its default value."""
    manager = _manager()
    key, defn = _find(request, manager)
    await manager.reset(key)
    await remember("setting.reset", key)
    request.session.flash("admin_status", _("Reset {setting} to its default.", setting=defn.label))
    return redirect(address("settings.index"), status=303)


_ACRONYMS = frozenset({"ai", "api", "cdn", "dns", "http", "oauth", "s3", "seo", "smtp", "sso"})


def _group_title(name: str) -> str:
    lowered = name.strip().lower()
    if lowered in _ACRONYMS:
        return lowered.upper()
    return lowered.replace("_", " ").replace("-", " ").capitalize()


def _default_text(defn: Setting[Any]) -> str:
    if defn.secret:
        return _("Set") if defn.default else _("Empty")
    if isinstance(defn.default, bool):
        return _("On") if defn.default else _("Off")
    if defn.default == "":
        return _("Empty")
    return text_of(defn.default)


def _address(action: str, key: str) -> str:
    return address(f"settings.{action}", key_text(key))


def _manager() -> SettingsManager:
    manager = require_app("karu_admin").settings
    if not manager.defined_keys():
        raise NotFoundError
    return manager


def _find(request: Request, manager: SettingsManager) -> tuple[str, Setting[Any]]:
    key = key_from(request.path_value("setting"))
    try:
        defn = manager.definition(key)
    except ValueError as exc:
        raise NotFoundError from exc
    if defn is None:
        raise NotFoundError
    return key, defn
