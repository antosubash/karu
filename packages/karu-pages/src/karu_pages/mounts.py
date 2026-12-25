"""CSP-safe mount points for blocks that a script draws in the browser."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu import jsonlib
from markupsafe import Markup

_CLIENT_MOUNT_TPL = Markup(
    '<div class="{cls}" data-kp-client="{widget}" data-kp-block-id="{id}">'
    "{fallback}"
    '<script type="application/json" class="kp-client-props">{payload}</script>'
    "</div>"
)
_CLIENT_FALLBACK_TPL = Markup('<div class="kp-map-fallback">{text}</div>')


def safe_json(value: Any) -> Markup:  # noqa: ANN401 - arbitrary JSON-serializable payload
    """Serialize ``value`` to JSON safe for ``<script type="application/json">``."""
    return Markup(jsonlib.html_safe_json_dumps(value))  # noqa: S704 - HTML-escaped JSON payload


def client_mount(
    widget: str,
    props: Mapping[str, Any],
    *,
    block_id: str = "",
    class_name: str = "kp-client-root",
    fallback: str | Markup = "",
) -> Markup:
    """Emit a CSP-safe hydration root mounted by ``window.KaruPages.register(widget, fn)``."""
    rendered_fallback = (
        fallback
        if isinstance(fallback, Markup)
        else (_CLIENT_FALLBACK_TPL.format(text=fallback) if fallback else Markup(""))
    )
    return _CLIENT_MOUNT_TPL.format(
        cls=class_name,
        widget=widget,
        id=block_id,
        fallback=rendered_fallback,
        payload=safe_json(dict(props)),
    )
