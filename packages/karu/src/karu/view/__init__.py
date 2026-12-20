"""Synchronous Jinja2 views, vendor asset serving, and publishing helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.errors import KaruError
from karu._internal.scope import get_attr_without_masking, require_app, require_unit
from karu.view.assets import VendorAssets
from karu.view.commands import VendorPublishCommand
from karu.view.engine import ViewEngine, ViewNotFoundError, share_on_unit
from karu.web.response import Response

__all__ = [
    "VendorAssets",
    "VendorPublishCommand",
    "ViewEngine",
    "ViewNotFoundError",
    "share",
    "vendor_asset",
    "view",
]


def view(
    name: str,
    data: Mapping[str, Any] | None = None,
    *,
    status: int = 200,
) -> Response:
    """Render a named template using the current request's application ViewEngine."""
    app = require_app("view")
    engine = get_attr_without_masking(app, "views")
    if not isinstance(engine, ViewEngine):
        raise KaruError("Application does not have a configured ViewEngine.")
    return engine.view(name, data, status=status)


def share(key: str, value: Any) -> None:
    """Share request-scoped view context with all templates rendered in this UnitScope."""
    unit = require_unit("share")
    share_on_unit(unit, key, value)


def vendor_asset(ns: str, rel_path: str) -> str:
    """Return the content-hashed URL for a registered vendor asset."""
    app = require_app("vendor_asset")
    assets = get_attr_without_masking(app, "vendor_assets")
    if not isinstance(assets, VendorAssets):
        raise KaruError("Application does not have configured VendorAssets.")
    return assets.asset_url(ns, rel_path)
