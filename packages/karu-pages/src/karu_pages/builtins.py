"""Built-in responsive page builder components."""

from __future__ import annotations

from karu.i18n import gettext_noop

from karu_pages.chrome_components import chrome_components
from karu_pages.components import Component, Prop, Slot
from karu_pages.extra_components import extra_components
from karu_pages.map_component import map_component


def builtin_components() -> tuple[Component, ...]:
    """Return the 21 built-in components (Layout, Content, Media, Marketing, Navigation)."""
    return (
        # --- Layout ---
        Component(
            type="section",
            label=gettext_noop("Section"),
            category=gettext_noop("Layout"),
            icon="section",
            description=gettext_noop(
                "Full-width container with theme, padding, and nested blocks."
            ),
            template="pages::blocks/section",
            props=(
                Prop(
                    name="theme",
                    label=gettext_noop("Background"),
                    kind="select",
                    default="default",
                    options=(
                        ("default", gettext_noop("Default")),
                        ("muted", gettext_noop("Muted")),
                        ("accent", gettext_noop("Accent")),
                        ("dark", gettext_noop("Dark")),
                    ),
                ),
                Prop(
                    name="padding",
                    label=gettext_noop("Spacing"),
                    kind="select",
                    default="md",
                    options=(
                        ("sm", gettext_noop("Compact")),
                        ("md", gettext_noop("Normal")),
                        ("lg", gettext_noop("Spacious")),
                    ),
                ),
                Prop(
                    name="width",
                    label=gettext_noop("Content width"),
                    kind="select",
                    default="normal",
                    options=(
                        ("narrow", gettext_noop("Narrow")),
                        ("normal", gettext_noop("Normal")),
                        ("wide", gettext_noop("Wide")),
                        ("full", gettext_noop("Full")),
                    ),
                ),
            ),
            slots=(Slot(name="children", label=gettext_noop("Section content")),),
        ),
        Component(
            type="columns",
            label=gettext_noop("Columns"),
            category=gettext_noop("Layout"),
            icon="columns",
            description=gettext_noop("Responsive 2-column or 3-column grid with droppable slots."),
            template="pages::blocks/columns",
            props=(
                Prop(
                    name="count",
                    label=gettext_noop("Columns"),
                    kind="select",
                    default="2",
                    options=(
                        ("2", gettext_noop("2 columns")),
                        ("3", gettext_noop("3 columns")),
                    ),
                ),
                Prop(
                    name="gap",
                    label=gettext_noop("Gap"),
                    kind="select",
                    default="md",
                    options=(
                        ("sm", gettext_noop("Small")),
                        ("md", gettext_noop("Medium")),
                        ("lg", gettext_noop("Large")),
                    ),
                ),
            ),
            slots=(
                Slot(name="col_1", label=gettext_noop("Column 1")),
                Slot(name="col_2", label=gettext_noop("Column 2")),
                Slot(name="col_3", label=gettext_noop("Column 3")),
            ),
        ),
        Component(
            type="divider",
            label=gettext_noop("Divider"),
            category=gettext_noop("Layout"),
            icon="divider",
            description=gettext_noop("Horizontal rule or vertical breathing space."),
            template="pages::blocks/divider",
            props=(
                Prop(
                    name="style",
                    label=gettext_noop("Style"),
                    kind="select",
                    default="line",
                    options=(
                        ("line", gettext_noop("Line")),
                        ("space", gettext_noop("Empty space")),
                    ),
                ),
                Prop(
                    name="size",
                    label=gettext_noop("Size"),
                    kind="select",
                    default="md",
                    options=(
                        ("sm", gettext_noop("Small")),
                        ("md", gettext_noop("Medium")),
                        ("lg", gettext_noop("Large")),
                    ),
                ),
            ),
        ),
        # --- Content ---
        Component(
            type="heading",
            label=gettext_noop("Heading"),
            category=gettext_noop("Content"),
            icon="heading",
            description=gettext_noop("Section or page heading with optional eyebrow text."),
            template="pages::blocks/heading",
            props=(
                Prop(name="eyebrow", label=gettext_noop("Eyebrow"), kind="text", default=""),
                Prop(
                    name="text",
                    label=gettext_noop("Heading text"),
                    kind="text",
                    default=gettext_noop("Build pages visually"),
                    required=True,
                ),
                Prop(
                    name="level",
                    label=gettext_noop("Level"),
                    kind="select",
                    default="h2",
                    options=(
                        ("h1", gettext_noop("H1 — Page title")),
                        ("h2", gettext_noop("H2 — Section")),
                        ("h3", gettext_noop("H3 — Subsection")),
                    ),
                ),
                Prop(
                    name="align",
                    label=gettext_noop("Alignment"),
                    kind="select",
                    default="left",
                    options=(
                        ("left", gettext_noop("Left")),
                        ("center", gettext_noop("Center")),
                        ("right", gettext_noop("Right")),
                    ),
                ),
            ),
        ),
        Component(
            type="text",
            label=gettext_noop("Text"),
            category=gettext_noop("Content"),
            icon="text",
            description=gettext_noop("Clean multi-paragraph body copy."),
            template="pages::blocks/text",
            props=(
                Prop(
                    name="body",
                    label=gettext_noop("Content"),
                    kind="textarea",
                    default=gettext_noop(
                        "Write clear, focused copy here. Separate paragraphs with a blank line "
                        "to keep your page easy to scan."
                    ),
                ),
                Prop(
                    name="align",
                    label=gettext_noop("Alignment"),
                    kind="select",
                    default="left",
                    options=(
                        ("left", gettext_noop("Left")),
                        ("center", gettext_noop("Center")),
                        ("right", gettext_noop("Right")),
                    ),
                ),
                Prop(
                    name="lead",
                    label=gettext_noop("Larger lead text"),
                    kind="boolean",
                    default=False,
                ),
            ),
        ),
        Component(
            type="quote",
            label=gettext_noop("Quote"),
            category=gettext_noop("Content"),
            icon="quote",
            description=gettext_noop("Highlighted testimonial or pull quote."),
            template="pages::blocks/quote",
            props=(
                Prop(
                    name="quote",
                    label=gettext_noop("Quote"),
                    kind="textarea",
                    default=gettext_noop(
                        "Shipping new landing pages went from two days of deploys to ten minutes."
                    ),
                ),
                Prop(
                    name="author", label=gettext_noop("Author"), kind="text", default="Ada Lovelace"
                ),
                Prop(
                    name="role",
                    label=gettext_noop("Role"),
                    kind="text",
                    default=gettext_noop("Head of Product"),
                ),
                Prop(
                    name="align",
                    label=gettext_noop("Alignment"),
                    kind="select",
                    default="left",
                    options=(
                        ("left", gettext_noop("Left")),
                        ("center", gettext_noop("Center")),
                    ),
                ),
            ),
        ),
        Component(
            type="faq",
            label=gettext_noop("FAQ"),
            category=gettext_noop("Content"),
            icon="faq",
            description=gettext_noop("Collapsible questions and answers with zero JavaScript."),
            template="pages::blocks/faq",
            props=(
                Prop(
                    name="heading",
                    label=gettext_noop("Heading"),
                    kind="text",
                    default=gettext_noop("Frequently asked questions"),
                ),
                Prop(
                    name="items",
                    label=gettext_noop("Questions"),
                    kind="items",
                    default=(
                        {
                            "question": gettext_noop("How does the page builder work?"),
                            "answer": gettext_noop(
                                "Drag components onto the canvas, customize their properties, "
                                "and publish."
                            ),
                        },
                        {
                            "question": gettext_noop("Can we add our own components?"),
                            "answer": gettext_noop(
                                "Yes. Pass custom Component definitions to PagesPackage in "
                                "bootstrap.py."
                            ),
                        },
                    ),
                    item_fields=(
                        Prop(
                            name="question",
                            label=gettext_noop("Question"),
                            kind="text",
                            default=gettext_noop("Question"),
                        ),
                        Prop(
                            name="answer",
                            label=gettext_noop("Answer"),
                            kind="textarea",
                            default=gettext_noop("Answer"),
                        ),
                    ),
                ),
            ),
        ),
        # --- Media ---
        Component(
            type="image",
            label=gettext_noop("Image"),
            category=gettext_noop("Media"),
            icon="image",
            description=gettext_noop("Responsive image with alt text, aspect ratio, and caption."),
            template="pages::blocks/image",
            props=(
                Prop(
                    name="src",
                    label=gettext_noop("Image URL"),
                    kind="image",
                    default="",
                    placeholder=gettext_noop("https://example.com/photo.jpg or /images/hero.png"),
                ),
                Prop(name="alt", label=gettext_noop("Alt text"), kind="text", default=""),
                Prop(name="caption", label=gettext_noop("Caption"), kind="text", default=""),
                Prop(
                    name="aspect",
                    label=gettext_noop("Aspect ratio"),
                    kind="select",
                    default="auto",
                    options=(
                        ("auto", gettext_noop("Natural")),
                        ("16-9", gettext_noop("16:9 Wide")),
                        ("4-3", gettext_noop("4:3 Standard")),
                        ("1-1", gettext_noop("1:1 Square")),
                    ),
                ),
                Prop(
                    name="rounded",
                    label=gettext_noop("Rounded corners"),
                    kind="boolean",
                    default=True,
                ),
            ),
        ),
        map_component(),
        # --- Marketing ---
        Component(
            type="hero",
            label=gettext_noop("Hero"),
            category=gettext_noop("Marketing"),
            icon="hero",
            description=gettext_noop("Bold headline banner with primary and secondary actions."),
            template="pages::blocks/hero",
            props=(
                Prop(
                    name="eyebrow",
                    label=gettext_noop("Eyebrow"),
                    kind="text",
                    default=gettext_noop("Welcome"),
                ),
                Prop(
                    name="heading",
                    label=gettext_noop("Headline"),
                    kind="text",
                    default=gettext_noop("A headline that says what you offer"),
                ),
                Prop(
                    name="subheading",
                    label=gettext_noop("Subheading"),
                    kind="textarea",
                    default=gettext_noop(
                        "Say in a sentence or two what you offer and who it is for."
                    ),
                ),
                Prop(
                    name="primary_label",
                    label=gettext_noop("Primary button"),
                    kind="text",
                    default=gettext_noop("Get started"),
                ),
                Prop(
                    name="primary_url", label=gettext_noop("Primary URL"), kind="url", default="#"
                ),
                Prop(
                    name="secondary_label",
                    label=gettext_noop("Secondary button"),
                    kind="text",
                    default=gettext_noop("Learn more"),
                ),
                Prop(
                    name="secondary_url",
                    label=gettext_noop("Secondary URL"),
                    kind="url",
                    default="",
                ),
                Prop(
                    name="align",
                    label=gettext_noop("Alignment"),
                    kind="select",
                    default="center",
                    options=(
                        ("center", gettext_noop("Center")),
                        ("left", gettext_noop("Left")),
                    ),
                ),
                Prop(
                    name="theme",
                    label=gettext_noop("Theme"),
                    kind="select",
                    default="default",
                    options=(
                        ("default", gettext_noop("Default")),
                        ("muted", gettext_noop("Muted")),
                        ("accent", gettext_noop("Accent")),
                        ("dark", gettext_noop("Dark")),
                    ),
                ),
            ),
        ),
        Component(
            type="cards",
            label=gettext_noop("Feature cards"),
            category=gettext_noop("Marketing"),
            icon="cards",
            description=gettext_noop("Grid of feature or content cards with optional links."),
            template="pages::blocks/cards",
            props=(
                Prop(
                    name="heading",
                    label=gettext_noop("Section heading"),
                    kind="text",
                    default=gettext_noop("Why choose us"),
                ),
                Prop(
                    name="columns",
                    label=gettext_noop("Columns"),
                    kind="select",
                    default="3",
                    options=(
                        ("2", gettext_noop("2 columns")),
                        ("3", gettext_noop("3 columns")),
                    ),
                ),
                Prop(
                    name="items",
                    label=gettext_noop("Cards"),
                    kind="items",
                    default=(
                        {
                            "title": gettext_noop("First reason"),
                            "body": gettext_noop("Describe one thing your visitors get."),
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": gettext_noop("Second reason"),
                            "body": gettext_noop("Describe another, in a sentence or two."),
                            "link_label": "",
                            "link_url": "",
                        },
                        {
                            "title": gettext_noop("Third reason"),
                            "body": gettext_noop("Say what sets you apart."),
                            "link_label": "",
                            "link_url": "",
                        },
                    ),
                    item_fields=(
                        Prop(
                            name="title",
                            label=gettext_noop("Title"),
                            kind="text",
                            default=gettext_noop("Card title"),
                        ),
                        Prop(
                            name="body",
                            label=gettext_noop("Description"),
                            kind="textarea",
                            default=gettext_noop("Card copy"),
                        ),
                        Prop(
                            name="link_label",
                            label=gettext_noop("Link text"),
                            kind="text",
                            default="",
                        ),
                        Prop(
                            name="link_url", label=gettext_noop("Link URL"), kind="url", default=""
                        ),
                    ),
                ),
            ),
        ),
        Component(
            type="stats",
            label=gettext_noop("Stats"),
            category=gettext_noop("Marketing"),
            icon="stats",
            description=gettext_noop("Highlight key numbers and metrics in a clean row."),
            template="pages::blocks/stats",
            props=(
                Prop(
                    name="items",
                    label=gettext_noop("Metrics"),
                    kind="items",
                    default=(
                        {"value": "99.9%", "label": gettext_noop("Uptime")},
                        {"value": "< 15ms", "label": gettext_noop("Server render")},
                        {"value": "0 KB", "label": gettext_noop("Public page JS")},
                    ),
                    item_fields=(
                        Prop(
                            name="value", label=gettext_noop("Value"), kind="text", default="100%"
                        ),
                        Prop(
                            name="label",
                            label=gettext_noop("Label"),
                            kind="text",
                            default=gettext_noop("Metric"),
                        ),
                    ),
                ),
            ),
        ),
        Component(
            type="cta",
            label=gettext_noop("Call to action"),
            category=gettext_noop("Marketing"),
            icon="cta",
            description=gettext_noop("Focused conversion banner with a single action button."),
            template="pages::blocks/cta",
            props=(
                Prop(
                    name="heading",
                    label=gettext_noop("Heading"),
                    kind="text",
                    default=gettext_noop("Ready to publish your next page?"),
                ),
                Prop(
                    name="body",
                    label=gettext_noop("Description"),
                    kind="textarea",
                    default=gettext_noop(
                        "Start with a template or drag blocks into place in seconds."
                    ),
                ),
                Prop(
                    name="button_label",
                    label=gettext_noop("Button label"),
                    kind="text",
                    default=gettext_noop("Start building"),
                ),
                Prop(name="button_url", label=gettext_noop("Button URL"), kind="url", default="#"),
                Prop(
                    name="theme",
                    label=gettext_noop("Theme"),
                    kind="select",
                    default="accent",
                    options=(
                        ("accent", gettext_noop("Accent")),
                        ("dark", gettext_noop("Dark")),
                        ("muted", gettext_noop("Muted")),
                    ),
                ),
            ),
        ),
        *extra_components(),
        *chrome_components(),
    )
