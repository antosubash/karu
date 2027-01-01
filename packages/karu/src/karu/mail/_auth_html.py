"""The HTML of the mails that Karu itself sends, in the colors of the app's brand."""

from __future__ import annotations

import re
from html import escape

from markupsafe import Markup
from markupsafe import escape as markup_escape

from karu._internal.scope import current_app
from karu.brand.contrast import contrast_ratio
from karu.brand.models import Brand, ColorValue, ThemeTokens
from karu.i18n._translate import current_locale, text_direction, tr

__all__ = ["branded_html", "notice_html"]

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
_DEFAULTS = ThemeTokens()
_ON_DEEP = "#ffffff"
_DEEP_CONTRAST = 9.0
_PAGE_COLORS = ("bg", "surface", "border", "ink", "ink_muted")  # read together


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


def _deep(color: str) -> str:
    """Return ``color``, darkened until white text on it is easy to read.

    The pages calculate ``--karu-accent-deep`` in the browser, which a mail app can't do.
    """
    digits = color[1:] if len(color) == 7 else "".join(digit * 2 for digit in color[1:])
    channels = [int(digits[at : at + 2], 16) for at in (0, 2, 4)]
    shades = (
        "#" + "".join(f"{channel * percent // 100:02x}" for channel in channels)
        for percent in range(100, -1, -5)
    )
    return next(shade for shade in shades if contrast_ratio(shade, _ON_DEEP) >= _DEEP_CONTRAST)


def notice_html(
    title: str,
    intro: str,
    outro: str,
    *,
    button: str = "",
    url: str = "",
    code: str = "",
    link_hint: str = "",
    brand: Brand | None = None,
) -> Markup:
    """Return a mail with a heading, a text and a button for ``url``, or a ``code`` to copy.

    Mail apps drop style sheets and don't know ``light-dark()``, so each element has its own
    plain, light colors, and tables make the layout. The texts are escaped. ``link_hint`` is the
    line above the plain address, for a package with translations of its own; without it, Karu's
    is used, which the app translates. ``brand`` takes the place of the app's.
    """
    brand = _brand_in_use(brand)
    *_, ink, muted = _colors(brand.tokens, *_PAGE_COLORS)
    accent, on_accent = _colors(brand.tokens, "accent", "on_accent")
    small = f"margin:24px 0 0;font-size:14px;line-height:1.5;color:{muted};"
    parts = [
        f'<h1 style="margin:0 0 12px;font-size:24px;line-height:1.25;color:{ink};">'
        f"{escape(title)}</h1>",
        f'<p style="margin:0;font-size:16px;line-height:1.5;color:{ink};">{escape(intro)}</p>',
    ]
    if url:
        link = escape(url)
        parts.append(
            '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px 0 0;">'
            f'<tr><td bgcolor="{accent}" style="border-radius:12px;">'
            f'<a href="{link}" style="display:inline-block;padding:15px 24px;font-size:16px;'
            f'font-weight:600;text-decoration:none;color:{on_accent};">{escape(button)}</a>'
            "</td></tr></table>"
        )
        copy = escape(link_hint or tr("If the button doesn't work, open this address:"))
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
    return branded_html(title, Markup("".join(parts)), brand=brand)  # noqa: S704


def branded_html(title: str, content: str, *, brand: Brand | None = None) -> Markup:
    """Return an HTML mail with ``content`` in a card, whose top has the name of the app's brand.

    It is in the current language and direction, in the light colors of the brand. ``content``
    is escaped unless it is ``Markup``. ``brand`` takes the place of the app's.
    """
    brand = _brand_in_use(brand)
    bg, surface, border, ink, _muted = _colors(brand.tokens, *_PAGE_COLORS)
    font = f"font-family:{escape(brand.tokens.font_sans)};"
    direction = text_direction()
    side = "right" if direction == "rtl" else "left"
    deep = _deep(*_colors(brand.tokens, "accent"))
    band = (
        f'<tr><td bgcolor="{deep}" align="{side}" style="padding:20px 24px;'
        f"border-radius:16px 16px 0 0;font-size:18px;font-weight:700;color:{_ON_DEEP};"
        f'overflow-wrap:anywhere;word-break:break-word;">{escape(brand.name)}</td></tr>'
        if brand.name
        else ""
    )
    return Markup(  # noqa: S704 - everything put in is escaped
        f'<!doctype html><html lang="{escape(current_locale())}" dir="{direction}"><head>'
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<meta name="color-scheme" content="light"><title>{escape(title)}</title></head>'
        f'<body style="margin:0;padding:0;background:{bg};">'
        # Webmail drops the attributes of <html>, so the direction is repeated here.
        f'<table role="presentation" dir="{direction}" width="100%" cellpadding="0" '
        f'cellspacing="0" bgcolor="{bg}"><tr><td align="center" style="padding:32px 16px;{font}">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:560px;"><tr><td align="{side}">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'bgcolor="{surface}" style="border:1px solid {border};border-radius:16px;">'
        # A long name or address breaks in place of making the mail wider than a phone.
        f'{band}<tr><td style="padding:28px 24px;color:{ink};overflow-wrap:anywhere;'
        f'word-break:break-word;">{markup_escape(content)}</td></tr>'
        "</table>"
        "</td></tr></table></td></tr></table></body></html>"
    )


def _brand_in_use(brand: Brand | None) -> Brand:
    if brand is not None:
        return brand
    app = current_app()
    return Brand() if app is None else app.brand
