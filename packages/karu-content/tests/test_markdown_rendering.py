"""Markdown in entries, and rich text in pages: links, code and long texts."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from karu_pages.richtext import render_richtext

from karu_content.markdown import render_markdown, strip_markdown


@pytest.mark.parametrize("render", [render_markdown, render_richtext])
def test_markdown_drops_nul_characters(render: Any) -> None:
    assert render("`\x00CODE1\x00` [a\x00LINK0\x00](/b)") == render("`CODE1` [aLINK0](/b)")


@pytest.mark.parametrize("render", [render_markdown, render_richtext])
def test_markdown_links_keep_their_addresses(render: Any) -> None:
    html = render("[a `x`](https://example.com/Foo_(bar)?ids[]=1) and [b](/c) `y` [z](/()")

    assert '<a href="https://example.com/Foo_(bar)?ids[]=1"' in html
    assert "a <code>x</code></a> and " in html
    assert '<a href="/c">b</a> <code>y</code>' in html


@pytest.mark.parametrize("render", [render_markdown, render_richtext, strip_markdown])
@pytest.mark.parametrize("piece", ["[a](", "[a](/b) ", "`a` ", "[a](()"])
async def test_the_time_for_markdown_grows_with_its_length(render: Any, piece: str) -> None:
    async def seconds(count: int) -> float:
        loop = asyncio.get_running_loop()
        runs = []
        for _ in range(2):
            start = loop.time()
            render(piece * count)
            runs.append(loop.time() - start)
        return min(runs)

    # The time grows with the length, not with its square.
    assert await seconds(20_000) < 40 * max(await seconds(2_000), 0.001)
