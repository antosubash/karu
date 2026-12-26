"""What an app says about itself as an installable app: ``Options(pwa=PWA())``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from karu.head.guard import guard_text, guard_url

__all__ = ["PWA", "AppIcon", "Display", "Orientation", "Screenshot", "ShareTarget", "Shortcut"]

type Display = Literal["standalone", "fullscreen", "minimal-ui", "browser"]
type Orientation = Literal[
    "any", "natural", "portrait", "portrait-primary", "portrait-secondary",
    "landscape", "landscape-primary", "landscape-secondary",
]  # fmt: skip

_DISPLAYS = ("standalone", "fullscreen", "minimal-ui", "browser")
_PURPOSES = frozenset({"any", "maskable", "monochrome"})
_FILE_TYPE_RE = re.compile(r"[a-z]+/[a-z0-9.+*-]+|\.[a-z0-9]+", re.IGNORECASE)
_SIZES_RE = re.compile(r"any|[1-9]\d*x[1-9]\d*(?: [1-9]\d*x[1-9]\d*)*")


def local_path(value: str, name: str) -> str:
    """Check that ``value`` is a path of this site, such as ``/orders?new=1``."""
    if not guard_url(value).startswith("/"):
        raise ValueError(f"PWA {name} must be a path of this site such as '/orders': {value!r}.")
    return value.strip()


def _required(value: str, name: str) -> str:
    if not (text := guard_text(value)):
        raise ValueError(f"PWA {name} must not be empty.")
    return text


def _check_sizes(value: str, name: str) -> None:
    if _SIZES_RE.fullmatch(value) is None:
        raise ValueError(f"PWA {name} sizes must look like '512x512' or 'any': {value!r}.")


@dataclass(frozen=True, slots=True)
class AppIcon:
    """An icon of your own. A ``maskable`` one keeps its drawing in the middle 80 percent."""

    src: str
    sizes: str
    type: str = "image/png"
    purpose: str = "any"

    def __post_init__(self) -> None:
        guard_url(self.src)
        _check_sizes(self.sizes, "icon")
        if self.sizes == "any" and self.type != "image/svg+xml":
            raise ValueError(
                f"PWA icon sizes can only be 'any' with type='image/svg+xml': {self.src!r}."
            )
        if not self.purpose.split() or not _PURPOSES.issuperset(self.purpose.split()):
            raise ValueError(f"PWA icon purpose must be of {sorted(_PURPOSES)}: {self.purpose!r}.")


@dataclass(frozen=True, slots=True)
class Shortcut:
    """An entry of the menu that a long press on the app's icon opens. ``name`` is translated."""

    name: str
    url: str
    description: str = ""
    icons: tuple[AppIcon, ...] = ()

    def __post_init__(self) -> None:
        _required(self.name, "shortcut name")
        local_path(self.url, "shortcut url")


@dataclass(frozen=True, slots=True)
class Screenshot:
    """A picture for the install dialog. ``narrow`` is for phones and ``wide`` for computers."""

    src: str
    sizes: str
    type: str = "image/png"
    form_factor: Literal["narrow", "wide"] = "narrow"
    label: str = ""

    def __post_init__(self) -> None:
        guard_url(self.src)
        _check_sizes(self.sizes, "screenshot")


@dataclass(frozen=True, slots=True)
class ShareTarget:
    """Show the app in the share menu of the device. Works in Chromium, once it is installed.

    What is shared opens the page at ``action``, with ``title``, ``text`` and ``url`` in the
    query. ``files`` names the types that the app also takes, such as ``("image/*", ".pdf")``. The
    page gets those from ``<input type="file" data-pwa-shared-files>``.
    """

    action: str
    files: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if re.search(r"[?#]", local_path(self.action, "share_target action")):
            raise ValueError(
                f"PWA share_target action must be a path without a query: {self.action!r}."
            )
        if isinstance(self.files, str):
            raise TypeError("ShareTarget.files must be a tuple of types such as ('image/*',).")
        for kind in self.files:
            if _FILE_TYPE_RE.fullmatch(kind) is None:
                raise ValueError(
                    f"ShareTarget.files must be types such as 'image/*' or '.pdf': {kind!r}."
                )


@dataclass(frozen=True, slots=True)
class PWA:
    """Make the app installable, with a page for when there is no connection.

    Everything has a default: the name, description, colors and icons come from the ``Brand``.
    ``name``, ``short_name``, ``description`` and the texts of shortcuts and screenshots are
    translated. ``offline_view`` is a view to show without a connection, in place of Karu's own.
    ``precache`` lists files to keep on the device from the first visit, which everyone may see.
    ``share_target`` lets other apps share with this one.

    ``form_notice=False`` leaves out the notice about forms that wait for a connection and their
    list, for an app that shows them in its own way.

    ``push`` is the path of the route that stores who gets push notifications. It turns them on.

    ``enabled=False`` takes the service worker off the browsers that have it. Leave it for a few
    weeks before you remove ``Options.pwa``, because it works at a visitor's next visit.
    """

    name: str = ""
    short_name: str = ""
    description: str = ""
    start_url: str = "/"
    display: Display = "standalone"
    orientation: Orientation | None = None
    categories: tuple[str, ...] = ()
    icons: tuple[AppIcon, ...] = ()
    shortcuts: tuple[Shortcut, ...] = ()
    screenshots: tuple[Screenshot, ...] = ()
    share_target: ShareTarget | None = None
    offline_view: str | None = None
    precache: tuple[str, ...] = ()
    push: str | None = field(default=None, kw_only=True)
    form_notice: bool = field(default=True, kw_only=True)
    enabled: bool = field(default=True, kw_only=True)

    def __post_init__(self) -> None:
        for text in (self.name, self.short_name, self.description):
            guard_text(text)
        local_path(self.start_url, "start_url")
        if self.push is not None:
            local_path(self.push, "push")
        for path in self.precache:
            local_path(path, "precache")
        if self.display not in _DISPLAYS:
            raise ValueError(f"PWA display must be one of {_DISPLAYS}: {self.display!r}.")
        for icons in (self.icons, *(shortcut.icons for shortcut in self.shortcuts)):
            if any(not isinstance(icon, AppIcon) for icon in icons):
                raise TypeError("PWA icons must be AppIcon objects.")
        if self.share_target is not None and not isinstance(self.share_target, ShareTarget):
            raise TypeError("PWA share_target must be a ShareTarget.")
