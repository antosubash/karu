"""Built-in starter page presets ('blank', 'landing', 'about')."""

from __future__ import annotations

from typing import Any

from karu.i18n import gettext_noop

from karu_pages.blocks import new_block_id
from karu_pages.builder import Preset


def builtin_presets() -> tuple[Preset, ...]:
    """Return the default starter page presets shown on ``/builder/new``."""
    return (
        Preset(
            name="blank",
            label=gettext_noop("Blank page"),
            description=gettext_noop("Start from an empty drag-and-drop canvas."),
            blocks=lambda: starter_preset("blank"),
        ),
        Preset(
            name="landing",
            label=gettext_noop("Landing page"),
            description=gettext_noop("Hero banner, feature cards, and call to action."),
            blocks=lambda: starter_preset("landing"),
        ),
        Preset(
            name="about",
            label=gettext_noop("About page"),
            description=gettext_noop("Heading, story paragraphs, and key stats."),
            blocks=lambda: starter_preset("about"),
        ),
    )


def starter_preset(name: str) -> list[dict[str, Any]]:
    """Return a fresh list of blocks for a starter template ('blank', 'landing', 'about')."""
    if name == "landing":
        return [
            {
                "id": new_block_id(),
                "type": "hero",
                "props": {
                    "eyebrow": "Welcome",
                    "heading": "Launch your next idea faster",
                    "subheading": (
                        "Compose responsive pages visually with drag-and-drop components "
                        "and publish clean HTML directly from Karu."
                    ),
                    "primary_label": "Get started",
                    "primary_url": "#features",
                    "secondary_label": "Read FAQ",
                    "secondary_url": "#faq",
                    "align": "center",
                    "theme": "muted",
                },
                "slots": {},
            },
            {
                "id": new_block_id(),
                "type": "cards",
                "props": {
                    "heading": "Everything you need to ship pages",
                    "columns": "3",
                    "items": [
                        {
                            "title": "Visual composition",
                            "body": (
                                "Drag blocks from the palette, reorder them, and nest inside "
                                "columns."
                            ),
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": "Fast by default",
                            "body": (
                                "Published pages render as clean semantic HTML with zero client JS."
                            ),
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": "Your components",
                            "body": (
                                "Extend the palette with your own Jinja2 templates or Python "
                                "renderers."
                            ),
                            "link_label": "",
                            "link_url": "",
                        },
                    ],
                },
                "slots": {},
            },
            {
                "id": new_block_id(),
                "type": "cta",
                "props": {
                    "heading": "Ready to go live?",
                    "body": "Preview your changes anytime and hit Publish when you are happy.",
                    "button_label": "Contact us",
                    "button_url": "/",
                    "theme": "accent",
                },
                "slots": {},
            },
        ]
    if name == "about":
        return [
            {
                "id": new_block_id(),
                "type": "heading",
                "props": {
                    "eyebrow": "About us",
                    "text": "Crafted for speed and clarity",
                    "level": "h1",
                    "align": "left",
                },
                "slots": {},
            },
            {
                "id": new_block_id(),
                "type": "text",
                "props": {
                    "body": (
                        "Tell visitors who you are, what you build, and why it matters.\n\n"
                        "Every block on this page can be edited, moved, or replaced right in "
                        "the visual editor."
                    ),
                    "align": "left",
                    "lead": True,
                },
                "slots": {},
            },
            {
                "id": new_block_id(),
                "type": "stats",
                "props": {
                    "items": [
                        {"value": "100%", "label": "Server rendered"},
                        {"value": "12+", "label": "Built-in blocks"},
                        {"value": "1", "label": "Line to install"},
                    ]
                },
                "slots": {},
            },
        ]
    return []
