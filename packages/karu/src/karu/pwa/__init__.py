"""Installable apps: web app manifest, service worker, icons and offline page.

Turn it on with ``Options(pwa=PWA())`` and ``{{ pwa_head() }}`` in the ``<head>`` of your layout.
"""

from karu.pwa.config import PWA, AppIcon, Display, Orientation, Screenshot, Shortcut

__all__ = ["PWA", "AppIcon", "Display", "Orientation", "Screenshot", "Shortcut"]
