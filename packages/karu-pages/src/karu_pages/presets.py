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
                    "heading": "A headline that says what you offer",
                    "subheading": "Say in a sentence or two what you offer and who it is for.",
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
                    "heading": "Why choose us",
                    "columns": "3",
                    "items": [
                        {
                            "title": "First reason",
                            "body": "Describe one thing your visitors get.",
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": "Second reason",
                            "body": "Describe another, in a sentence or two.",
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": "Third reason",
                            "body": "Say what sets you apart.",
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
                    "heading": "Ready to start?",
                    "body": "Tell visitors what to do next.",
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
                    "text": "Who we are",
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
                        "Tell visitors who you are, what you do, and why it matters.\n\n"
                        "Say how you started and who is behind it."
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
                        {"value": "2020", "label": "Founded"},
                        {"value": "10", "label": "People"},
                        {"value": "500", "label": "Customers"},
                    ]
                },
                "slots": {},
            },
        ]
    return []
