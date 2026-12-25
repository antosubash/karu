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

from karu.i18n._translate import tr
from karu.log._secret_text import normalize_extra_keys, redact_text
from karu.log.scrubber import REDACTED, is_refused_secret, is_secret_key, scrub_value
from karu.web._page import built_in_page
from karu.web.request import Request
from karu.web.response import Response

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
# Long lines scroll inside their own box, and headers wrap, so that it fits a phone.
_DEBUG_STYLE = """
main{max-width:80rem;margin:auto;
padding:1.5rem max(1.25rem,env(safe-area-inset-left,0px),env(safe-area-inset-right,0px))}
h1 span{color:var(--karu-danger,inherit)}
h2{margin:1.75rem 0 .5rem;font-size:1.125rem}
.message{font-size:1.125rem;overflow-wrap:anywhere;white-space:pre-wrap}
pre,table{width:100%;border:1px solid var(--karu-border,GrayText);
border-radius:var(--karu-radius,.625rem);background:var(--karu-surface,Canvas)}
pre{margin:0;padding:1rem;overflow-x:auto;tab-size:4}
code{overflow-wrap:anywhere}
pre,td,code{font:.875rem/1.6 var(--karu-font-mono,ui-monospace,monospace)}
summary{color:var(--karu-ink-muted,inherit);cursor:pointer}
table{border-spacing:0;table-layout:fixed}
th,td{padding:.4rem 1rem;text-align:start;vertical-align:top;overflow-wrap:anywhere}
th{width:38%;font-size:.875rem;color:var(--karu-ink-muted,inherit)}
"""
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


def _has_home(request: Request) -> bool:
    """Return whether there is a first page to go to, other than the one that failed."""
    router = getattr(request._app, "_router", None)
    return (
        router is not None
        and request.path != "/"
        and router.match("GET", "/", request.hostname).kind == "match"
    )


def render_prod_html(
    status: int, detail: str, *, request: Request | None = None, retry: str | None = None
) -> Response:
    """The page a visitor gets when the app has no ``errors/`` view for ``status``."""
    links = ""
    if retry is not None:
        links += f'<a href="{html.escape(retry)}">{html.escape(tr("Try again"))}</a>'
    if request is not None and _has_home(request):
        # The address that failed can hold a token, which the Referer header would pass on.
        links += f'<a href="/" rel="noreferrer">{html.escape(tr("Back home"))}</a>'
    nav = f"<nav>{links}</nav>" if links else ""
    if status == 419:
        heading = tr("Page Expired")
        body = (
            f'<p class="code">{status}</p>'
            f"<h1>{html.escape(heading)}</h1>"
            f"<p>{html.escape(detail)}</p>{nav}"
        )
    else:
        heading = detail
        body = f'<p class="code">{status}</p><h1>{html.escape(heading)}</h1>{nav}'
    return built_in_page(
        f"{status} — {heading}",
        body,
        app=request._app if request is not None else None,
        status=status,
    )


def render_debug_html(request: Request, exc: BaseException, status: int, detail: str) -> Response:
    """The page with the traceback that a developer gets for a server error."""
    exc_name = type(exc).__name__
    message = scrub_secret_text(str(exc), request) or detail
    raw_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    safe_tb = _collapse_library_frames(scrub_secret_text(raw_tb, request))
    header_rows = "".join(
        f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>"
        for k, v in scrub_headers(request.headers, extra_secret_keys=_app_secret_keys(request))
    )
    return built_in_page(
        f"{status} {exc_name}",
        f"<h1>{status} — <span>{html.escape(exc_name)}</span></h1>"
        f'<p class="message">{html.escape(message)}</p>'
        f"<p><strong>Request:</strong> <code>{html.escape(request.method)} "
        f"{html.escape(request.path)}</code></p>"
        f'<h2>Traceback</h2><pre tabindex="0" role="region" aria-label="Traceback">{safe_tb}</pre>'
        f"<h2>Headers</h2><table>{header_rows}</table>",
        app=request._app,
        status=status,
        body_class="debug",
        style=_DEBUG_STYLE,
        english=True,
    )
