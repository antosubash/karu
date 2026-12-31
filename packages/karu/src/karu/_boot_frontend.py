"""Lazy builders and App mixin for the frontend: views, Vite, head tags, Inertia, translations."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from markupsafe import Markup

from karu._internal.errors import StartupError
from karu._internal.fs import resolve_app_dir

__all__ = [
    "FrontendAppMixin",
    "build_brand",
    "build_pwa",
    "build_translations",
    "init_frontend_state",
    "reset_frontend_state",
    "warn_weak_colors",
]


def init_frontend_state(app: Any, registrar: Any) -> None:
    """Attach the packages' views and assets, and the lazy state, onto App."""
    app._view_namespaces = dict(registrar.view_namespaces)
    app._vendor_asset_dirs = dict(registrar.vendor_asset_dirs)
    reset_frontend_state(app)


def reset_frontend_state(app: Any) -> None:
    """Drop what the lazy properties built."""
    app._views = app._vendor_assets = app._vite = app._head_config = app._inertia = None


def build_brand(app: Any) -> Any:
    """Resolve and validate ``Options.brand`` at boot, falling back to ``APP_NAME``."""
    from karu.brand.models import Brand

    opt = app.options.brand
    if opt is None:
        return Brand(name=app.config.app.name)
    resolved = opt(app.config) if callable(opt) else opt
    if not isinstance(resolved, Brand):
        raise TypeError(
            "Options.brand must be a Brand or callable returning Brand, "
            f"got {type(resolved).__name__}."
        )
    return resolved.with_default_name(app.config.app.name)


def build_pwa(app: Any, mounted: Any) -> Any:
    """Return what serves ``Options.pwa``, or ``None`` without it."""
    if mounted is None:
        return None
    from karu.pwa.runtime import PwaRuntime

    return PwaRuntime(app, mounted)


def check_offline_view(app: Any) -> None:
    """Stop the start when ``PWA.offline_view`` names no view, or no browser gets the worker."""
    view = app.pwa.pwa.offline_view if app.pwa is not None and app.pwa.pwa.enabled else None
    if view is not None and not app.views.exists(view):
        raise StartupError([ValueError(f"PWA offline_view {view!r} was not found in the views.")])


def _pwa_head(app: Any, *, brand: Any = None, language: str | None = None) -> Markup:
    """The ``pwa_head()`` of templates, which may call it in every app.

    A layout that has no icon tags of its own passes ``brand``, and gets them in every app.
    """
    runtime = app.pwa
    if runtime is not None and runtime.pwa.enabled:
        return runtime.head(brand=brand, language=language)
    if brand is None:
        return Markup()
    from karu.pwa.runtime import brand_icon_tags

    return Markup("\n".join(brand_icon_tags(brand)))  # noqa: S704


def warn_weak_colors(app: Any) -> None:
    """In debug mode, warn about brand colors that are too hard to read."""
    if not app.config.app.debug or str(app.config.app.env).strip().lower() == "testing":
        return
    from karu._boot_lifecycle import log_app_warning
    from karu.brand.contrast import contrast_problems

    if problems := contrast_problems(app.brand.tokens):
        log_app_warning(app.logger, "brand.low_contrast", "; ".join(problems) + ".")


def build_translations(app: Any, registrar: Any) -> Any:
    """Load every language at boot. Raises ``TranslationFileError`` or ``ValueError``."""
    from karu.i18n.catalog import Translations

    raw, cfg = app.options.locales_path, app.config
    path = None if raw is None else resolve_app_dir(app, raw, fallback_cwd=True)
    return Translations(
        path,
        default=cfg.app.locale,
        package_paths=tuple(reversed(registrar.translation_dirs)),
        auto_reload=cfg.app.env == "local" or cfg.app.debug,
    )


def _public_dir(app: Any) -> Path:
    return resolve_app_dir(app, app.options.public_path or app.config.views.public_path)


def _build_head_config(app: Any) -> Any:
    from karu.head.models import HeadConfig

    opt = app.options.head
    if callable(opt):
        cfg = opt(app.config)
    elif isinstance(opt, HeadConfig):
        cfg = opt
    else:
        cfg = HeadConfig(site_name=app.brand.name)
    if app.options.brand is not None and isinstance(cfg, HeadConfig):
        cfg = replace(
            cfg,
            site_name=cfg.site_name or app.brand.name,
            default_icons=cfg.default_icons or app.brand.icons(),
            default_theme_colors=cfg.default_theme_colors or app.brand.theme_colors(),
        )
    return cfg


def _build_vendor_assets(app: Any) -> Any:
    from karu.view.assets import VendorAssets

    assets = VendorAssets(_public_dir(app))
    for ns, path in app._vendor_asset_dirs.items():
        assets.register(ns, path)
    return assets


def _build_vite(app: Any) -> Any:
    from karu.vite.vite import Vite

    return Vite(_public_dir(app), app_env=app.config.app.env, asset_url=app.config.app.asset_url)


def _build_views(app: Any) -> Any:
    from karu.brand.middleware import theme_mode
    from karu.head.head import Head
    from karu.view._head_global import HeadGlobal
    from karu.view.engine import ViewEngine

    raw = app.options.views_path or app.config.views.path
    engine = ViewEngine(
        resolve_app_dir(app, raw), app_env=app.config.app.env, debug=app.config.app.debug
    )
    for ns, path in app._view_namespaces.items():
        engine.register_namespace(ns, path)
    engine.register_function("head", HeadGlobal(lambda: Head(app.head_config)))
    engine.register_function("vite", app.vite.tags)
    engine.register_function("vite_react_refresh", app.vite.react_refresh)
    engine.register_function("vendor_asset", app.vendor_assets.asset_url)
    engine.register_function("asset", app.vendor_assets.public_url)
    engine.register_function("theme_stylesheet", lambda: app.theme_stylesheet.url)
    engine.register_function("theme_mode", theme_mode)
    engine.register_function("pwa_head", partial(_pwa_head, app))
    engine.share("brand", app.brand)
    if app.options.configure_views is not None:
        app.options.configure_views(engine)
    return engine


class FrontendAppMixin:
    """Lazy ``app.views``, ``app.vite``, ``app.head_config`` and ``app.inertia``."""

    _views: Any
    _vendor_assets: Any
    _vite: Any
    _head_config: Any
    _inertia: Any

    @property
    def views(self) -> Any:
        if self._views is None:
            self._views = _build_views(self)
        return self._views

    @property
    def vendor_assets(self) -> Any:
        if self._vendor_assets is None:
            self._vendor_assets = _build_vendor_assets(self)
        return self._vendor_assets

    @property
    def vite(self) -> Any:
        if self._vite is None:
            self._vite = _build_vite(self)
        return self._vite

    @property
    def head_config(self) -> Any:
        if self._head_config is None:
            self._head_config = _build_head_config(self)
        return self._head_config

    @property
    def inertia(self) -> Any:
        if self._inertia is None:
            from karu.inertia.render import build_inertia_manager

            self._inertia = build_inertia_manager(self)
        return self._inertia
