"""Runtime settings UI and maintenance action handlers for ``/monitor/settings``."""

from __future__ import annotations

from typing import Any

from karu import require_app, services_of
from karu.errors import NotFoundError
from karu.settings import MemorySettingsStore, Setting, SettingsManager, parse_setting_input
from karu.web import Request, Response, redirect

from karu_monitor.pages import page, route_url
from karu_monitor.recorder import recording_paused
from karu_monitor.settings import MONITOR_RECORDING, MonitorConfig
from karu_monitor.store import clear_all


async def index(request: Request) -> Response:
    """Render all ``monitor.*`` runtime settings for live editing."""
    cfg = services_of(MonitorConfig)
    manager = _manager()
    with recording_paused():
        overrides = await manager.overrides()
    definitions = manager.definitions_snapshot()
    rows: list[dict[str, Any]] = []
    for key in cfg.runtime_keys:
        defn = definitions.get(key)
        if defn is None:
            continue
        is_overridden = key in overrides
        current = overrides.get(key, defn.default)
        rows.append(
            {
                "key": key,
                "label": defn.label,
                "description": defn.description,
                "kind": defn.kind,
                "value": current,
                "default_text": _default_text(defn),
                "overridden": is_overridden,
                "save_url": route_url("settings.update", key),
                "reset_url": route_url("settings.destroy", key) if is_overridden else "",
            }
        )
    in_memory = isinstance(manager.store, MemorySettingsStore)
    return await page(
        request,
        "settings/index",
        {
            "rows": rows,
            "in_memory": in_memory,
            "clear_url": route_url("settings.clear"),
        },
        section="settings",
    )


async def update(request: Request) -> Response:
    """Validate and save one ``monitor.*`` runtime setting."""
    manager = _manager()
    key, defn = _find(request, manager)
    form = await request.form()
    raw_item = form.get("value", "false" if defn.kind == "bool" else "")
    raw = raw_item if isinstance(raw_item, str) else ("false" if defn.kind == "bool" else "")
    try:
        parsed = parse_setting_input(defn, raw)
        with recording_paused():
            await manager.set(key, parsed)
            manager.flush_cache()
    except ValueError as exc:
        request.session.flash("monitor_problem", str(exc))
        return redirect(route_url("settings.index"), status=303)
    request.session.flash("monitor_status", f"Saved {defn.label}.")
    return redirect(route_url("settings.index"), status=303)


async def destroy(request: Request) -> Response:
    """Reset one ``monitor.*`` runtime setting back to its default value."""
    manager = _manager()
    key, defn = _find(request, manager)
    with recording_paused():
        await manager.reset(key)
        manager.flush_cache()
    request.session.flash("monitor_status", f"Reset {defn.label} to its default.")
    return redirect(route_url("settings.index"), status=303)


async def toggle_recording(request: Request) -> Response:
    """Flip ``monitor.recording`` on or off from the header quick button."""
    manager = _manager()
    with recording_paused():
        current = bool(await manager.get(MONITOR_RECORDING))
        await manager.set(MONITOR_RECORDING, not current)
        manager.flush_cache()
    state = "paused" if current else "resumed"
    request.session.flash("monitor_status", f"Recording {state}.")
    return redirect(route_url("overview"), status=303)


async def clear_entries(request: Request) -> Response:
    """Delete all recorded monitor entries from the UI."""
    deleted = await clear_all()
    request.session.flash("monitor_status", f"Cleared {deleted} recorded entry(ies).")
    return redirect(route_url("settings.index"), status=303)


def _manager() -> SettingsManager:
    return require_app("karu_monitor").settings


def _find(request: Request, manager: SettingsManager) -> tuple[str, Setting[Any]]:
    key = request.path_value("key")
    cfg = services_of(MonitorConfig)
    if key not in cfg.runtime_keys:
        raise NotFoundError("Unknown monitor setting.")
    defn = manager.definitions_snapshot().get(key)
    if defn is None:
        raise NotFoundError("Unknown monitor setting.")
    return key, defn


def _default_text(defn: Setting[Any]) -> str:
    if isinstance(defn.default, bool):
        return "On" if defn.default else "Off"
    if defn.default == "":
        return "Empty"
    return str(defn.default)
