"""The web app manifest, which tells a browser how to install the app."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

from karu.i18n._translate import current_locale, gettext, text_direction
from karu.pwa.config import AppIcon
from karu.pwa.icons import ICON_SIZES

if TYPE_CHECKING:
    from karu.brand.models import Brand
    from karu.pwa.config import PWA, ShareTarget

__all__ = ["SHARE_PATH", "app_names", "build_manifest"]

SHARE_PATH: Final = "/_karu/pwa/share"
_SHORT = 12  # what fits below an icon


def app_names(pwa: PWA, brand: Brand) -> tuple[str, str]:
    """The app's name and the shorter one below its icon, in the current language."""
    name = pwa.name or brand.name
    full = gettext(name) if name else ""
    if pwa.short_name:
        return full, gettext(pwa.short_name)
    return full, full if len(full) <= _SHORT else full.split()[0]


def _icon(icon: AppIcon) -> dict[str, str]:
    return {"src": icon.src, "sizes": icon.sizes, "type": icon.type, "purpose": icon.purpose}


def _drawn_icons(icon_url: Any) -> Iterable[dict[str, str]]:
    for size in ICON_SIZES:
        for purpose in ("any", "maskable"):
            yield _icon(AppIcon(icon_url(f"icon-{size}"), f"{size}x{size}", purpose=purpose))
    size = ICON_SIZES[-1]
    yield _icon(AppIcon(icon_url(f"mono-{size}"), f"{size}x{size}", purpose="monochrome"))


def _background(brand: Brand) -> str:
    """A manifest has one color; pages have a light and a dark one, in ``<meta>`` tags."""
    background = brand.tokens.bg
    if isinstance(background, str):
        return background
    return background.dark if brand.tokens.color_scheme == "dark" else background.light


def _share_target(target: ShareTarget) -> dict[str, Any]:
    params: dict[str, Any] = {name: name for name in ("title", "text", "url")}
    if not target.files:
        return {"action": target.action, "method": "GET", "params": params}
    params["files"] = [{"name": "files", "accept": list(target.files)}]
    return {
        # Only the service worker answers here, and then opens `action`. The app's own forms can
        # be sent to `action`, so the two must differ.
        "action": SHARE_PATH,
        "method": "POST",
        "enctype": "multipart/form-data",
        "params": params,
    }


def build_manifest(pwa: PWA, brand: Brand, *, icon_url: Any) -> dict[str, Any]:
    """Return the manifest in the current language. ``icon_url`` gives a drawn icon's address."""
    name, short_name = app_names(pwa, brand)
    description = pwa.description or brand.tagline
    color = _background(brand)
    manifest: dict[str, Any] = {
        "id": "/",  # stays the same when start_url changes, so installed apps stay one app
        "name": name,
        "short_name": short_name,
        "description": gettext(description) if description else None,
        "lang": current_locale(),
        "dir": text_direction(),
        "start_url": pwa.start_url,
        "scope": "/",
        "display": pwa.display,
        "orientation": pwa.orientation,
        "background_color": color,
        "theme_color": color,
        "categories": list(pwa.categories),
        "icons": [_icon(icon) for icon in pwa.icons] or list(_drawn_icons(icon_url)),
        "shortcuts": [
            {
                "name": gettext(shortcut.name),
                "url": shortcut.url,
                **({"description": gettext(shortcut.description)} if shortcut.description else {}),
                **({"icons": [_icon(icon) for icon in shortcut.icons]} if shortcut.icons else {}),
            }
            for shortcut in pwa.shortcuts
        ],
        "screenshots": [
            {
                "src": shot.src,
                "sizes": shot.sizes,
                "type": shot.type,
                "form_factor": shot.form_factor,
                **({"label": gettext(shot.label)} if shot.label else {}),
            }
            for shot in pwa.screenshots
        ],
        "share_target": _share_target(pwa.share_target) if pwa.share_target else None,
    }
    return {key: value for key, value in manifest.items() if value not in (None, "", [])}
