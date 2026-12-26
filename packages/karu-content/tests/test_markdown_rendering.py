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


def test_pictures_and_tables() -> None:
    html = render_markdown(
        '![A <river>](/pages/_media/3)\n\n| a | b |\n|:--|--:|\n| 1 | **2** |\n\n<b onclick="x">'
    )

    assert '<img src="/pages/_media/3" alt="A &lt;river&gt;" loading="lazy">' in html
    assert '<th align="left">a</th>' in html
    assert '<td align="right"><strong>2</strong></td>' in html
    assert "style=" not in html
    assert "<b " not in html
    assert strip_markdown("![A river](/r.png)\n\n| a | b |\n|--|--|\n| 1 | 2 |") == (
        "A river\n\na | b\n1 | 2"
    )


@pytest.mark.parametrize(
    "address", ["javascript:alert(1)", "data:image/svg+xml,x", "//evil.example", "mailto:a@b.c"]
)
def test_a_picture_from_elsewhere_than_the_web_is_its_description(address: str) -> None:
    assert render_markdown(f"![cat]({address})") == "<p>cat</p>"


@pytest.mark.parametrize("address", ["javascript:alert(1)", "JaVaScRiPt:x", "//evil.example"])
def test_an_unsafe_link_keeps_only_its_text(address: str) -> None:
    assert render_markdown(f"[**go**]({address})") == "<p><strong>go</strong></p>"


def test_the_language_of_a_fence_cannot_add_attributes() -> None:
    assert render_markdown('```a"b\nx\n```') == "<pre><code>x\n</code></pre>"
