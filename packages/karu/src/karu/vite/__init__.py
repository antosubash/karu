"""Vite manifest and local-only HMR integration for Karu."""

from __future__ import annotations

from karu.vite.assets import build_asset_handler
from karu.vite.vite import Vite

__all__ = ["Vite", "build_asset_handler"]
