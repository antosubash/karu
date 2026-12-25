"""Karu's built-in HTML error pages: the plain one for visitors and the debug page."""

from __future__ import annotations

import html
import os
import re
import sysconfig
import traceback
from collections.abc import Collection
from itertools import groupby
from pathlib import Path
from typing import Any

from karu.i18n._translate import current_locale, tr
from karu.log._secret_text import normalize_extra_keys, redact_text
from karu.log.scrubber import REDACTED, is_refused_secret, is_secret_key, scrub_value
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import html as html_response

__all__ = [
    "SECRET_HEADERS",
    "render_debug_html",
    "render_prod_html",
    "scrub_headers",
    "scrub_secret_text",
]

SECRET_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "proxy-authorization",
        "x-api-key",
        "x-auth-token",
        "x-csrf-token",
    }
)

_MIN_SECRET_LENGTH = 6
_RIGHT_TO_LEFT = frozenset({"ar", "ckb", "dv", "fa", "he", "ps", "sd", "ug", "ur", "yi"})
_STYLE = (
    "<style>:root{color-scheme:var(--karu-color-scheme,light dark)}"
    "body{font-family:var(--karu-font-sans,system-ui,sans-serif);background:var(--karu-bg,Canvas);"
    "color:var(--karu-ink,CanvasText);margin:0;min-height:100dvh;display:grid;place-content:center;"
    "padding:2rem 1.25rem;text-align:center}"
    "h1{font-size:clamp(2.5rem,8vw,3.5rem);margin:0;line-height:1.1}"
    "p{font-size:1.0625rem;color:var(--karu-ink-muted,inherit);margin:.75rem 0 0}</style>"
)
# A traceback's frame line, also inside the margin that an exception group draws.
_FRAME_RE = re.compile(r'^[ |+]*File "(?P<file>.*)", line \d+')
# The source and caret lines under a frame.
_CONTINUATION_RE = re.compile(r"^[ |]*    ")
_LIBRARY_DIRS = tuple(
    directory + os.sep  # so that ``karu_app`` beside ``karu`` isn't taken for it
    for directory in {
        str(Path(__file__).resolve().parent.parent),  # Karu itself
        *(sysconfig.get_paths()[name] for name in ("stdlib", "purelib", "platlib")),
    }
)


def _is_secret_header(name: str, extra_secret_keys: Collection[str]) -> bool:
    return name.lower() in SECRET_HEADERS or is_secret_key(
        name, extra_secret_keys=extra_secret_keys
    )


def scrub_headers(
    headers: Any, *, extra_secret_keys: Collection[str] = ()
) -> list[tuple[str, str]]:
    """Return header (name, value) pairs with secrets replaced by [REDACTED]."""
    scrubbed: list[tuple[str, str]] = []
    for key, val in headers.items():
        if _is_secret_header(str(key), extra_secret_keys) or is_refused_secret(val):
            scrubbed.append((str(key), REDACTED))
        else:  # a Referer can have a token in its query
            shown = scrub_value(str(val), extra_secret_keys=extra_secret_keys)
            scrubbed.append((str(key), shown))
    return scrubbed


def scrub_secret_text(text: str, request: Request) -> str:
    """Redact secrets in ``text``, including the request's own secret header values."""
    keys = _app_secret_keys(request)
    values = {str(val) for key, val in request.headers.items() if _is_secret_header(key, keys)}
    # An error can name only the token, or only the value of one cookie.
    parts = [value.partition(" ")[2] for value in values]
    for separators in (";", "[;,]"):  # a cookie can hold a comma
        parts += [p.partition("=")[2] for value in values for p in re.split(separators, value)]
    parts += [part.strip(' "') for part in parts]
    # A shorter one is in many words, and is no secret.
    values.update(part for part in parts if len(part.strip()) >= _MIN_SECRET_LENGTH)
    return redact_text(text, normalize_extra_keys(keys), also=values)


def _app_secret_keys(request: Request) -> Collection[str]:
    """``Options.log_secret_keys`` of the app that answers ``request``."""
    options = getattr(request._app, "options", None)
    return getattr(options, "log_secret_keys", ())


def _is_library(filename: str) -> bool:
    return (
        filename.startswith("<frozen ")
        or "site-packages" in filename
        or filename.startswith(_LIBRARY_DIRS)
    )


def _collapse_library_frames(text: str) -> str:
    """Return the traceback as HTML, with each run of library frames folded away.

    The last frame stays open, because it is where the error was raised.
    """
    blocks: list[tuple[bool, str]] = []  # (is a library frame, text)
    for line in text.splitlines(keepends=True):
        frame = _FRAME_RE.match(line)
        if frame is not None:
            blocks.append((_is_library(frame["file"]), line))
        elif blocks and _CONTINUATION_RE.match(line):
            blocks[-1] = (blocks[-1][0], blocks[-1][1] + line)
        else:
            blocks.append((False, line))
    last = next((i for i in reversed(range(len(blocks))) if _FRAME_RE.match(blocks[i][1])), -1)
    if last >= 0:
        blocks[last] = (False, blocks[last][1])
    parts: list[str] = []
    for library, group in groupby(blocks, key=lambda block: block[0]):
        chunk = [html.escape(block, quote=True) for _, block in group]
        if library:
            summary = f"{len(chunk)} library frame{'s' if len(chunk) > 1 else ''}"
            parts.append(f"<details><summary>{summary}</summary>{''.join(chunk)}</details>")
        else:
            parts.extend(chunk)
    return "".join(parts)


def render_prod_html(
    status: int, detail: str, *, request: Request | None = None, retry: str | None = None
) -> Response:
    """The page a visitor gets when the app has no ``errors/`` view for ``status``."""
    from karu.brand.middleware import theme_mode

    safe_detail = html.escape(detail, quote=True)
    locale = current_locale()
    direction = "rtl" if locale.split("-")[0].split("_")[0].lower() in _RIGHT_TO_LEFT else "ltr"
    mode = theme_mode()
    theme_attr = f' data-theme="{html.escape(mode, quote=True)}"' if mode else ""

    app = request._app if request is not None else None
    sheet = getattr(app, "theme_stylesheet", None)
    brand_obj = getattr(app, "brand", None)
    brand_name = getattr(brand_obj, "name", "") if brand_obj is not None else ""
    title = (
        f"{status} — {safe_detail} · {html.escape(brand_name, quote=True)}"
        if brand_name
        else f"{status} — {safe_detail}"
    )
    link_tag = (
        f'<link rel="stylesheet" href="{html.escape(sheet.url, quote=True)}">'
        if sheet is not None
        else ""
    )
    retry_link = (
        f'<p><a href="{html.escape(retry, quote=True)}">{html.escape(tr("Try again"))}</a></p>'
        if retry is not None
        else ""
    )
    body = (
        "<!doctype html>"
        f'<html lang="{html.escape(locale, quote=True)}" dir="{direction}"{theme_attr}><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f"<title>{title}</title>{link_tag}{_STYLE}</head>"
        f"<body><main><h1>{status}</h1><p>{safe_detail}</p>{retry_link}</main></body></html>"
    )
    return html_response(body, status=status)


def render_debug_html(request: Request, exc: BaseException, status: int, detail: str) -> Response:
    """The page with the traceback that a developer gets for a server error."""
    exc_name = html.escape(type(exc).__name__, quote=True)
    raw_msg = scrub_secret_text(str(exc), request)
    safe_msg = html.escape(raw_msg, quote=True)
    safe_detail = html.escape(detail, quote=True)
    safe_method = html.escape(request.method, quote=True)
    safe_path = html.escape(request.path, quote=True)
    raw_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    safe_tb = _collapse_library_frames(scrub_secret_text(raw_tb, request))

    header_rows = "".join(
        f"<tr><th>{html.escape(k, quote=True)}</th><td>{html.escape(v, quote=True)}</td></tr>"
        for k, v in scrub_headers(request.headers, extra_secret_keys=_app_secret_keys(request))
    )
    body = (
        "<!doctype html>"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>{status} {exc_name}</title></head><body>"
        f"<h1>{status} — {exc_name}</h1>"
        f"<p>{safe_msg or safe_detail}</p>"
        f"<p><strong>Request:</strong> {safe_method} {safe_path}</p>"
        f"<pre>{safe_tb}</pre>"
        f"<h2>Headers</h2><table>{header_rows}</table>"
        "</body></html>"
    )
    return html_response(body, status=status)
