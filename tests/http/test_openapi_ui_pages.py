"""The two reference pages: dark colors, and nothing of the maker's own."""

from __future__ import annotations

import html
import json
import re

from karu.openapi.ui import render_scalar_ui, render_swagger_ui


def test_swagger_ui_follows_a_dark_system() -> None:
    page = render_swagger_ui(title="Shop", spec_url="/openapi.json")

    assert '"(prefers-color-scheme: dark)"' in page
    assert 'classList.add("dark-mode")' in page


def test_scalar_leaves_out_its_makers_tools() -> None:
    page = render_scalar_ui(title="Shop", spec_url="/openapi.json")

    assert 'data-url="/openapi.json"' in page
    found = re.search(r'data-configuration="([^"]*)"', page)
    assert found is not None
    assert json.loads(html.unescape(found[1])) == {
        "showDeveloperTools": "never",
        "agent": {"disabled": True},
        "hideClientButton": True,
        "telemetry": False,
    }
