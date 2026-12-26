"""Installable apps: web app manifest, service worker, icons and offline page.

Turn it on with ``Options(pwa=PWA())`` and ``{{ pwa_head() }}`` in the ``<head>`` of your layout.
"""

from karu.pwa.config import PWA, AppIcon, Display, Orientation, Screenshot, ShareTarget, Shortcut
from karu.pwa.once import OncePerSubmission

__all__ = [
    "PWA",
    "AppIcon",
    "Display",
    "OncePerSubmission",
    "Orientation",
    "Screenshot",
    "ShareTarget",
    "Shortcut",
]
