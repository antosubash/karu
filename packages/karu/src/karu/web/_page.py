"""The frame of the small pages that Karu shows by itself, in the look of the app's brand."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping
from html import escape
from typing import TYPE_CHECKING

from karu.i18n._translate import current_locale, text_direction
from karu.web.response import Response
from karu.web.response import html as html_response

if TYPE_CHECKING:
    from karu.app import App

__all__ = ["BUILT_IN_STYLE_SOURCE", "built_in_page"]

# The colors behind the commas are the system's, for a page shown without an app.
_STYLE = """
:root{color-scheme:var(--karu-color-scheme,light dark)}
*{box-sizing:border-box}
body{margin:0;min-height:100dvh;font:1rem/1.5 var(--karu-font-sans,system-ui,sans-serif);
background:var(--karu-bg,Canvas);color:var(--karu-ink,CanvasText)}
a{color:var(--karu-accent,LinkText)}
:focus-visible{outline:3px solid var(--karu-focus,Highlight);outline-offset:2px}
h1{margin:0;font-size:1.5rem;line-height:1.3;overflow-wrap:anywhere}
.notice{display:grid;align-content:center;justify-items:center;text-align:center;
padding:2rem max(1.25rem,env(safe-area-inset-left,0px),env(safe-area-inset-right,0px))}
.notice main{max-width:32rem;width:100%;min-width:0}
.notice p{margin:.75rem 0 0;color:var(--karu-ink-muted,inherit);overflow-wrap:anywhere}
.notice .code{margin:0 0 .5rem;font-weight:600;color:var(--karu-accent,inherit)}
nav,form{display:flex;flex-wrap:wrap;justify-content:center;gap:.75rem;margin-top:1.75rem}
nav a,button{display:inline-flex;align-items:center;min-height:2.75rem;padding:.5rem 1.15rem;
font:inherit;font-weight:600;text-decoration:none;cursor:pointer;color:var(--karu-ink,ButtonText);
background:var(--karu-surface,ButtonFace);border:1px solid var(--karu-field-border,ButtonBorder);
border-radius:var(--karu-radius,.625rem)}
nav a:first-child,button{color:var(--karu-on-accent,ButtonText);
background:var(--karu-accent,ButtonFace);border-color:var(--karu-accent,ButtonBorder)}
nav a:first-child:hover,button:hover{background:var(--karu-accent-hover,ButtonFace)}
"""

#: What ``style-src`` of a Content-Security-Policy names to let Karu's own error pages keep their
#: look, as in ``f"style-src 'self' {BUILT_IN_STYLE_SOURCE}"``.
BUILT_IN_STYLE_SOURCE = (
    f"'sha256-{base64.b64encode(hashlib.sha256(_STYLE.encode()).digest()).decode()}'"
)


def built_in_page(
    title: str,
    content: str,
    *,
    app: App | None,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
    body_class: str = "notice",
    style: str = "",
    head: str = "",
    english: bool = False,
) -> Response:
    """Wrap ``content``, which is HTML, in a page with the app's theme. ``title`` is plain text.

    ``head`` is more HTML for ``<head>``.

    An ``english`` page isn't translated, whatever the language of the visitor.
    """
    from karu.brand.middleware import theme_mode

    lang, direction = ("en", "ltr") if english else (current_locale(), text_direction())
    mode = theme_mode()
    theme = f' data-theme="{escape(mode)}"' if mode else ""
    links = ""
    # An error page must never fail itself, so it also works with an app that has no theme.
    if (sheet := getattr(app, "theme_stylesheet", None)) is not None:
        links = f'<link rel="stylesheet" href="{escape(sheet.url)}">'
    if (brand := getattr(app, "brand", None)) is not None:
        title = f"{title} · {brand.name}" if brand.name else title
        links += f'<link rel="icon" href="{escape(brand.favicon)}">' if brand.favicon else ""
    return html_response(
        f'<!doctype html><html lang="{escape(lang)}" dir="{direction}"{theme}><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f"<title>{escape(title)}</title>{links}{head}<style>{_STYLE}{style}</style></head>"
        f'<body class="{body_class}"><main>{content}</main></body></html>',
        status=status,
        headers=headers,
    )
