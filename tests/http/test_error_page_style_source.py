"""A strict Content-Security-Policy can allow the look of Karu's error pages."""

from __future__ import annotations

import base64
import hashlib
import re

from karu.web import BUILT_IN_STYLE_SOURCE
from karu.web._page import built_in_page


def test_the_style_source_names_what_the_page_inlines() -> None:
    page = built_in_page("Gone", "<h1>Gone</h1>", app=None).body.decode()
    style = re.search("<style>(.*?)</style>", page, re.DOTALL)
    assert style is not None
    digest = base64.b64encode(hashlib.sha256(style[1].encode()).digest()).decode()
    assert f"'sha256-{digest}'" == BUILT_IN_STYLE_SOURCE
