"""Unit and security tests for components, block validation, sanitization, and rendering."""

from __future__ import annotations

from pathlib import Path

import pytest
from markupsafe import Markup
from pages_app import Browser, app_options

from karu_pages import (
    BlockContext,
    BlockValidationError,
    Component,
    PagesPackage,
    Prop,
    Slot,
    builtin_components,
    default_block,
    normalize_slug,
    render_blocks,
    validate_blocks,
)
from karu_pages.blocks import MAX_BLOCKS_PER_PAGE, MAX_NESTING_DEPTH, safe_url
from karu_pages.components import build_registry


def test_component_validation_rejects_bad_definitions() -> None:
    with pytest.raises(ValueError, match="lowercase"):
        Component(type="BadType", label="Bad", template="pages::blocks/text")
    with pytest.raises(ValueError, match="either 'template' or 'render'"):
        Component(type="empty", label="Empty")
    with pytest.raises(ValueError, match="both 'template' and 'render'"):
        Component(
            type="both",
            label="Both",
            template="pages::blocks/text",
            render=lambda ctx: Markup(""),
        )
    with pytest.raises(ValueError, match="Select prop"):
        Prop("choice", "Choice", kind="select")
    with pytest.raises(ValueError, match="item_fields"):
        Prop("list", "List", kind="items")


def test_safe_url_blocks_dangerous_schemes() -> None:
    assert safe_url("") == ""
    assert safe_url("/pricing") == "/pricing"
    assert safe_url("http://[") is None
    assert safe_url("#features") == "#features"
    assert safe_url("https://example.com/img.png") == "https://example.com/img.png"
    assert safe_url("mailto:hi@example.com") == "mailto:hi@example.com"

    assert safe_url("javascript:alert(1)") is None
    assert safe_url("JAVASCRIPT:alert(1)") is None
    assert safe_url("data:text/html,<script>alert(1)</script>") is None
    assert safe_url("vbscript:msgbox(1)") is None
    assert safe_url("//evil.example/phish") is None
    assert safe_url("https://example.com/\nX-Header: 1") is None


def test_normalize_slug() -> None:
    assert normalize_slug("  Hello World!  ") == "hello-world"
    assert normalize_slug("Pricing_2026 / Pro") == "pricing-2026-pro"


def test_validate_blocks_nested_slots_and_deduplicates_ids() -> None:
    registry = build_registry((), defaults=builtin_components())
    raw = [
        {
            "id": "same_id",
            "type": "section",
            "props": {"theme": "muted", "padding": "lg", "width": "wide"},
            "slots": {
                "children": [
                    {
                        "id": "same_id",
                        "type": "columns",
                        "props": {"count": "2", "gap": "md"},
                        "slots": {
                            "col_1": [
                                {
                                    "type": "heading",
                                    "props": {"text": "Left column", "level": "h3"},
                                }
                            ],
                            "col_2": [
                                {
                                    "type": "text",
                                    "props": {"body": "Right copy\n\nSecond paragraph."},
                                }
                            ],
                        },
                    }
                ]
            },
        }
    ]
    cleaned = validate_blocks(raw, registry)
    assert len(cleaned) == 1
    assert cleaned[0]["id"] == "same_id"
    cols = cleaned[0]["slots"]["children"][0]
    assert cols["id"] != "same_id"
    assert cols["slots"]["col_1"][0]["props"]["text"] == "Left column"
    assert cols["slots"]["col_2"][0]["props"]["body"] == "Right copy\n\nSecond paragraph."


def test_validate_blocks_enforces_url_color_depth_and_count_limits() -> None:
    color_comp = Component(
        type="swatch",
        label="Swatch",
        props=(
            Prop("bg", "Color", kind="color", default="#2257bf"),
            Prop("size", "Size", kind="number", default=10, min_value=1, max_value=100),
        ),
        render=lambda ctx: Markup(""),
    )
    registry = build_registry((color_comp,), defaults=builtin_components())

    with pytest.raises(BlockValidationError, match="Unknown component"):
        validate_blocks([{"type": "nonexistent"}], registry)

    with pytest.raises(BlockValidationError, match="URL"):
        validate_blocks(
            [{"type": "hero", "props": {"primary_url": "javascript:alert(1)"}}],
            registry,
        )

    with pytest.raises(BlockValidationError, match="hex color"):
        validate_blocks([{"type": "swatch", "props": {"bg": "red; background:url(x)"}}], registry)

    with pytest.raises(BlockValidationError, match=r"on 'Swatch' must be at most 100"):
        validate_blocks([{"type": "swatch", "props": {"size": 999}}], registry)

    with pytest.raises(BlockValidationError, match="at most"):
        validate_blocks([{"type": "divider"}] * (MAX_BLOCKS_PER_PAGE + 1), registry)

    # Build a tree deeper than MAX_NESTING_DEPTH
    deep: dict[str, object] = {"type": "divider"}
    for _ in range(MAX_NESTING_DEPTH + 1):
        deep = {"type": "section", "slots": {"children": [deep]}}
    with pytest.raises(BlockValidationError, match="nested more than"):
        validate_blocks([deep], registry)


async def test_rendering_builtin_custom_template_and_xss_escaping(tmp_path: Path) -> None:
    views_dir = tmp_path / "views"
    (views_dir / "blocks").mkdir(parents=True)
    (views_dir / "blocks" / "banner.html").write_text(
        '<div class="custom-banner"><strong>{{ props.label }}</strong>{{ slots.body }}</div>',
        encoding="utf-8",
    )

    def render_badge(ctx: BlockContext) -> Markup:
        return Markup('<span class="py-badge">{}</span>').format(ctx.props["text"])

    custom_template_comp = Component(
        type="banner",
        label="Banner",
        template="blocks.banner",
        props=(Prop("label", "Label", default="Notice"),),
        slots=(Slot("body", "Body"),),
    )
    custom_py_comp = Component(
        type="badge",
        label="Badge",
        props=(Prop("text", "Text", default="Beta"),),
        render=render_badge,
    )

    pkg = PagesPackage(components=(custom_template_comp, custom_py_comp))
    async with Browser(app_options(pkg, views_path=str(views_dir))) as client, client.app.scope():
        blocks = [
            {
                "id": "b1",
                "type": "heading",
                "props": {"text": "<script>alert('xss')</script>", "level": "h1"},
            },
            {
                "id": "b2",
                "type": "banner",
                "props": {"label": "Promo"},
                "slots": {
                    "body": [default_block(custom_py_comp, block_id="b3")],
                },
            },
        ]
        html = str(await render_blocks(blocks, editing=False))
        assert "<script>alert('xss')</script>" not in html
        assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in html
        assert 'class="custom-banner"' in html
        assert 'class="py-badge">Beta</span>' in html

        editor_html = str(await render_blocks(blocks, editing=True))
        assert 'data-block-id="b2"' in editor_html
        assert 'data-slot-parent="b2"' in editor_html
        assert 'data-slot-name="body"' in editor_html


@pytest.mark.parametrize("block_type", ["richtext", "video", "button"])
async def test_block_keeps_to_the_page_margins(block_type: str) -> None:
    async with Browser(app_options()) as client, client.scope():
        props = {"url": "https://youtu.be/dQw4w9WgXcQ"} if block_type == "video" else {}
        block = {"type": block_type, "props": props}
        html = str(await render_blocks([block], editing=False))
    assert "kp-block kp-container" in html


@pytest.mark.parametrize("block_type", ["image", "video"])
async def test_an_empty_media_block_hints_only_the_editor(block_type: str) -> None:
    async with Browser(app_options()) as client, client.scope():
        public = str(await render_blocks([{"type": block_type}], editing=False))
        editor = str(await render_blocks([{"type": block_type}], editing=True))
    assert "<figure" not in public
    assert "<figure" in editor


@pytest.mark.parametrize("block_type", ["navbar", "footer"])
async def test_a_logo_is_not_followed_by_the_name_it_shows(block_type: str) -> None:
    props = {"brand_mode": "custom", "brand_name": "Little Plot", "logo_url": "/logo.svg"}
    props["menu_slug"] = ""  # no table of menus is needed
    async with Browser(app_options()) as client, client.scope():
        html = str(await render_blocks([{"type": block_type, "props": props}], editing=False))
    assert 'alt="Little Plot"' in html
    assert "kp-navbar-brand-name" not in html


async def test_stats_name_each_number_before_reading_it() -> None:
    async with Browser(app_options()) as client, client.scope():
        html = str(await render_blocks([{"type": "stats"}], editing=False))
    assert html.index("<dt") < html.index("<dd")
