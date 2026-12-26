"""The builder's content policy keeps the look of Karu's error pages."""

from __future__ import annotations

from karu.web import BUILT_IN_STYLE_SOURCE

from karu_pages.csp import page_csp


def test_the_policy_allows_the_style_of_the_error_pages() -> None:
    for editor in (False, True):
        assert BUILT_IN_STYLE_SOURCE in page_csp((), editor=editor)
