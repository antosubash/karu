"""The HTML of the mails that Karu itself sends, in the colors of the app's brand."""

from __future__ import annotations

import re
from html import escape

from karu._internal.scope import current_app
from karu.brand.models import Brand, ColorValue, ThemeTokens
from karu.i18n._translate import current_locale, text_direction, tr

__all__ = ["notice_html"]

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
_DEFAULTS = ThemeTokens()


def _light(value: ColorValue) -> str:
    return value if isinstance(value, str) else value.light


def _colors(tokens: ThemeTokens, *names: str) -> list[str]:
    """Return the light colors of ``names``, or Karu's own if a mail app may not know one.

    Colors that belong together are replaced together, so that the text stays readable.
    """
    colors = [_light(getattr(tokens, name)) for name in names]
    if all(_HEX_RE.fullmatch(color) for color in colors):
        return colors
    return [_light(getattr(_DEFAULTS, name)) for name in names]


def notice_html(
    title: str, intro: str, outro: str, *, button: str = "", url: str = "", code: str = ""
) -> str:
    """Return a mail with a heading, a text and a button for ``url``, or a ``code`` to copy.

    Mail apps drop style sheets and don't know ``light-dark()``, so each element has its own
    plain, light colors, and tables make the layout.
    """
    app = current_app()
    brand = Brand() if app is None else app.brand
    bg, surface, border, ink, muted = _colors(
        brand.tokens, "bg", "surface", "border", "ink", "ink_muted"
    )
    accent, on_accent = _colors(brand.tokens, "accent", "on_accent")
    font = f"font-family:{escape(brand.tokens.font_sans)};"
    small = f"margin:24px 0 0;font-size:14px;line-height:1.5;color:{muted};"
    parts = [
        f'<h1 style="margin:0 0 12px;font-size:22px;line-height:1.3;color:{ink};">'
        f"{escape(title)}</h1>",
        f'<p style="margin:0;font-size:16px;line-height:1.5;color:{ink};">{escape(intro)}</p>',
    ]
    if url:
        link = escape(url)
        parts.append(
            '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px 0 0;">'
            f'<tr><td bgcolor="{accent}" style="border-radius:8px;">'
            f'<a href="{link}" style="display:inline-block;padding:12px 22px;font-size:16px;'
            f'font-weight:600;text-decoration:none;color:{on_accent};">{escape(button)}</a>'
            "</td></tr></table>"
        )
        copy = escape(tr("If the button doesn't work, open this address:"))
        parts.append(
            f'<p style="{small}">{copy}<br>'
            # In the color of the text: the accent is only known to fit its own button.
            f'<a href="{link}" dir="ltr" style="color:{ink};word-break:break-all;">{link}</a></p>'
        )
    if code:
        parts.append(
            f'<p dir="ltr" style="margin:24px 0 0;font:16px/1.5 monospace;color:{ink};'
            f'word-break:break-all;">{escape(code)}</p>'
        )
    parts.append(f'<p style="{small}">{escape(outro)}</p>')
    direction = text_direction()
    side = "right" if direction == "rtl" else "left"
    name = (
        f'<p style="margin:0 0 16px;font-size:16px;font-weight:700;color:{ink};">'
        f"{escape(brand.name)}</p>"
        if brand.name
        else ""
    )
    return (
        f'<!doctype html><html lang="{escape(current_locale())}" dir="{direction}"><head>'
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<meta name="color-scheme" content="light"><title>{escape(title)}</title></head>'
        f'<body style="margin:0;padding:0;background:{bg};">'
        # Webmail drops the attributes of <html>, so the direction is repeated here.
        f'<table role="presentation" dir="{direction}" width="100%" cellpadding="0" '
        f'cellspacing="0" bgcolor="{bg}"><tr><td align="center" style="padding:32px 16px;{font}">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:560px;"><tr><td align="{side}">'
        f'{name}<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'bgcolor="{surface}" style="border:1px solid {border};border-radius:12px;">'
        f'<tr><td style="padding:28px 24px;">{"".join(parts)}</td></tr></table>'
        "</td></tr></table></td></tr></table></body></html>"
    )
