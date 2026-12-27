"""Registration-time builder allowing any package or app to extend ``karu-pages``."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu import Registrar
from karu import builder as karu_builder

from karu_pages.components import Component, ComponentRegistry, VendorAsset

type VendorStylesheet = VendorAsset

_SVG_PATH_RE = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz0-9.,\s+-]{1,2000}$")
_IDENT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


@dataclass(frozen=True, slots=True)
class Preset:
    """A starter page template shown on ``/builder/new`` and ``pages:create --preset``."""

    name: str
    label: str
    description: str
    blocks: Callable[[], list[dict[str, Any]]]

    def __post_init__(self) -> None:
        if not _IDENT_RE.fullmatch(self.name):
            raise ValueError(
                f"Preset name {self.name!r} must start with a lowercase letter and use "
                "only lowercase letters, digits, '-' or '_'."
            )
        if not callable(self.blocks):
            raise TypeError(
                f"Preset {self.name!r} blocks must be a callable returning block dicts."
            )


@dataclass(frozen=True, slots=True)
class SitemapEntry:
    """An address another package or the app lists in ``karu-pages``' ``sitemap.xml``."""

    path: str
    """The path on this app, as ``app.urls.route_path`` returns it."""

    updated_at: datetime | None = None
    """When it last changed. A value without a time zone is UTC."""

    def __post_init__(self) -> None:
        if not self.path.startswith("/"):
            raise ValueError(f"SitemapEntry path {self.path!r} must start with '/'.")


type SitemapSource = Callable[[], Awaitable[Iterable[SitemapEntry]]]


class PageBuilder:
    """Shared per-app builder obtained via ``extend(r)`` or ``karu.builder(r, PageBuilder)``.

    Any Karu package (listed before or after ``PagesPackage``) or the app's own ``register(r)``
    hook can register components, stylesheets, client-side scripts, palette icons, and starter
    presets without global state.
    """

    def __init__(self) -> None:
        self._base_components: list[Component] = []
        self._package_components: list[tuple[Component, bool]] = []
        self._app_components: list[Component] = []
        self._removed_types: set[str] = set()
        self._include_defaults: bool = True
        self._stylesheets: list[VendorAsset] = []
        self._scripts: list[VendorAsset] = []
        self._icons: dict[str, str] = {}
        self._base_presets: list[Preset] = []
        self._extra_presets: list[tuple[Preset, bool]] = []
        self._frozen_registry: ComponentRegistry | None = None
        self._frozen_presets: dict[str, Preset] | None = None
        self._sitemap_sources: list[SitemapSource] = []

    def component(self, *components: Component, replace: bool = False) -> PageBuilder:
        """Register one or more components from a package or application hook.

        Pass ``replace=True`` to intentionally override an existing component of the same
        ``type`` (such as replacing a built-in component).
        """
        self._ensure_mutable("component()")
        for item in components:
            if not isinstance(item, Component):
                raise TypeError(f"Expected a Component instance, got {item!r}.")
            self._package_components.append((item, replace))
        return self

    def remove(self, *component_types: str) -> PageBuilder:
        """Remove one or more registered component types from this app's palette."""
        self._ensure_mutable("remove()")
        for comp_type in component_types:
            self._removed_types.add(comp_type)
        return self

    def stylesheet(self, namespace: str, path: str) -> PageBuilder:
        """Load a vendor asset CSS file in both the visual studio and published pages.

        The package must also register ``r.vendor_assets(namespace, ...)``.
        """
        self._ensure_mutable("stylesheet()")
        ns, rel = namespace.strip(), path.strip().lstrip("/")
        if not ns or not rel:
            raise ValueError("stylesheet() requires a non-empty namespace and relative asset path.")
        entry = VendorAsset(namespace=ns, path=rel)
        if entry not in self._stylesheets:
            self._stylesheets.append(entry)
        return self

    def script(self, namespace: str, path: str) -> PageBuilder:
        """Load a client-side JS vendor asset in both the visual studio and published pages.

        Prefer declaring ``Component(scripts=(VendorAsset(...),))`` when a script is only
        needed on pages that actually include that component.
        """
        self._ensure_mutable("script()")
        ns, rel = namespace.strip(), path.strip().lstrip("/")
        if not ns or not rel:
            raise ValueError("script() requires a non-empty namespace and relative asset path.")
        entry = VendorAsset(namespace=ns, path=rel)
        if entry not in self._scripts:
            self._scripts.append(entry)
        return self

    def icon(self, name: str, svg_path: str) -> PageBuilder:
        """Register a custom SVG path (``d`` attribute) for palette icons."""
        self._ensure_mutable("icon()")
        if not _IDENT_RE.fullmatch(name):
            raise ValueError(
                f"Icon name {name!r} must start with a lowercase letter and use only "
                "lowercase letters, digits, '-' or '_'."
            )
        cleaned = svg_path.strip()
        if not _SVG_PATH_RE.fullmatch(cleaned):
            raise ValueError(f"Icon {name!r} must provide a valid SVG path 'd' attribute string.")
        self._icons[name] = cleaned
        return self

    def preset(self, *presets: Preset, replace: bool = False) -> PageBuilder:
        """Register one or more starter page presets shown on ``/builder/new``."""
        self._ensure_mutable("preset()")
        for item in presets:
            if not isinstance(item, Preset):
                raise TypeError(f"Expected a Preset instance, got {item!r}.")
            self._extra_presets.append((item, replace))
        return self

    def sitemap(self, source: SitemapSource) -> PageBuilder:
        """Add addresses to ``sitemap.xml``: ``source`` is awaited each time it is asked for.

        List only what anyone may read and search engines should show.
        """
        self._ensure_mutable("sitemap()")
        if not callable(source):
            raise TypeError(f"Expected an async function, got {source!r}.")
        self._sitemap_sources.append(source)
        return self

    @property
    def sitemap_sources(self) -> tuple[SitemapSource, ...]:
        """Return the sources registered via ``sitemap()``."""
        return tuple(self._sitemap_sources)

    def configure_package(
        self,
        *,
        defaults: Iterable[Component],
        include_defaults: bool,
        app_components: Sequence[Component],
        default_presets: Iterable[Preset],
    ) -> None:
        """Called once by ``PagesPackage.register()`` to attach its defaults and options."""
        self._ensure_mutable("configure_package()")
        self._include_defaults = include_defaults
        self._base_components = list(defaults) if include_defaults else []
        self._app_components = list(app_components)
        self._base_presets = list(default_presets)

    def finalize(self) -> ComponentRegistry:
        """Validate, build, and freeze the final registry and preset catalog."""
        if self._frozen_registry is not None:
            return self._frozen_registry

        by_type: dict[str, Component] = {}
        order: list[str] = []

        def _put(comp: Component) -> None:
            if comp.type not in by_type:
                order.append(comp.type)
            by_type[comp.type] = comp

        for comp in self._base_components:
            _put(comp)

        for comp, replace in self._package_components:
            if comp.type in by_type and not replace:
                raise ValueError(
                    f"Duplicate page builder component type {comp.type!r}. "
                    "Pass replace=True to override an existing component."
                )
            _put(comp)

        seen_app: set[str] = set()
        for comp in self._app_components:
            if comp.type in seen_app:
                raise ValueError(f"Duplicate custom component type {comp.type!r}.")
            seen_app.add(comp.type)
            _put(comp)

        final_components = [by_type[key] for key in order if key not in self._removed_types]
        if not final_components:
            raise ValueError("PagesPackage needs at least one registered component.")

        presets: dict[str, Preset] = {}
        for item in self._base_presets:
            presets[item.name] = item
        for item, replace in self._extra_presets:
            if item.name in presets and not replace:
                raise ValueError(
                    f"Duplicate page builder preset {item.name!r}. "
                    "Pass replace=True to override an existing preset."
                )
            presets[item.name] = item

        self._frozen_registry = ComponentRegistry(final_components)
        self._frozen_presets = presets
        return self._frozen_registry

    @property
    def registry(self) -> ComponentRegistry:
        """Return the finalized ``ComponentRegistry``."""
        return self.finalize()

    @property
    def stylesheets(self) -> tuple[VendorAsset, ...]:
        """Return global vendor stylesheets registered via ``stylesheet()``."""
        return tuple(self._stylesheets)

    @property
    def scripts(self) -> tuple[VendorAsset, ...]:
        """Return global vendor scripts registered via ``script()``."""
        return tuple(self._scripts)

    def all_stylesheets(self) -> tuple[VendorAsset, ...]:
        """Return all global + per-component stylesheets (used by the visual editor)."""
        seen: list[VendorAsset] = list(self._stylesheets)
        for comp in self.registry.all():
            for sheet in comp.stylesheets:
                if sheet not in seen:
                    seen.append(sheet)
        return tuple(seen)

    def all_scripts(self) -> tuple[VendorAsset, ...]:
        """Return all global + per-component scripts (used by the visual editor)."""
        seen: list[VendorAsset] = list(self._scripts)
        for comp in self.registry.all():
            for script in comp.scripts:
                if script not in seen:
                    seen.append(script)
        return tuple(seen)

    def assets_for_blocks(
        self,
        blocks: Sequence[Any],
    ) -> tuple[tuple[VendorAsset, ...], tuple[VendorAsset, ...]]:
        """Return ``(stylesheets, scripts)`` required by ``blocks`` plus global assets.

        Pages that contain no client-rendered components receive an empty ``scripts`` tuple
        unless global scripts were registered via ``PageBuilder.script()``.
        """
        used_types: set[str] = set()
        _collect_block_types(blocks, used_types)
        return self.assets_for_types(used_types)

    def assets_for_types(
        self, used_types: Iterable[str]
    ) -> tuple[tuple[VendorAsset, ...], tuple[VendorAsset, ...]]:
        """Return ``(stylesheets, scripts)`` required by the given component types."""
        type_set = set(used_types)
        registry = self.registry
        sheets: list[VendorAsset] = list(self._stylesheets)
        scripts: list[VendorAsset] = list(self._scripts)
        for comp in registry.all():
            if comp.type not in type_set:
                continue
            for sheet in comp.stylesheets:
                if sheet not in sheets:
                    sheets.append(sheet)
            for script in comp.scripts:
                if script not in scripts:
                    scripts.append(script)
        return tuple(sheets), tuple(scripts)

    @property
    def icons(self) -> dict[str, str]:
        """Return custom SVG path definitions registered for palette icons."""
        return dict(self._icons)

    @property
    def presets(self) -> tuple[Preset, ...]:
        """Return all starter page presets in display order."""
        self.finalize()
        return tuple((self._frozen_presets or {}).values())

    def get_preset(self, name: str) -> Preset | None:
        """Look up a registered starter preset by machine name."""
        self.finalize()
        return (self._frozen_presets or {}).get(name)

    def _ensure_mutable(self, method: str) -> None:
        if self._frozen_registry is not None:
            raise RuntimeError(
                f"Cannot call PageBuilder.{method} after startup has finalized the registry."
            )


def _collect_block_types(blocks: Sequence[Any], out: set[str]) -> None:
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if isinstance(btype, str):
            out.add(btype)
        slots = block.get("slots")
        if isinstance(slots, dict):
            for children in slots.values():
                if isinstance(children, list):
                    _collect_block_types(children, out)


def extend(registrar: Registrar) -> PageBuilder:
    """Return this app's ``PageBuilder`` so any package or app hook can add components.

    Safe to call regardless of whether ``PagesPackage`` is registered before or after the
    calling package — and harmless if ``PagesPackage`` is not enabled on the app.
    """
    return karu_builder(registrar, PageBuilder)
