"""Additional built-in components: richtext, button, video, form, and synced-block."""

from __future__ import annotations

from contextvars import ContextVar

import sqlalchemy as sa
from karu import db
from karu.i18n import gettext as _
from karu.i18n import gettext_noop
from markupsafe import Markup

from karu_pages.blocks import normalize_slug
from karu_pages.components import BlockContext, Component, Prop
from karu_pages.limits import MAX_SECTION_LEVELS, render_budget
from karu_pages.models import SyncedBlock

_ACTIVE_SYNCED_SLUGS: ContextVar[frozenset[str]] = ContextVar(
    "karu_pages_active_synced_slugs",
    default=frozenset(),
)


async def _render_synced_block(ctx: BlockContext) -> Markup:
    from karu_pages.renderer import render_blocks

    slug = normalize_slug(str(ctx.props.get("synced_slug", "")))
    if not slug:
        if ctx.editing:
            return Markup('<div class="kp-synced-placeholder">{}</div>').format(
                _("Pick a synced section in the settings panel to show its blocks here.")
            )
        return Markup("")

    active = _ACTIVE_SYNCED_SLUGS.get()
    if slug in active:
        if ctx.editing:
            return Markup('<div class="kp-synced-placeholder">{}</div>').format(
                _("Circular synced block reference detected.")
            )
        return Markup("")

    if len(active) >= MAX_SECTION_LEVELS:
        return Markup("")

    with render_budget() as budget:
        if slug not in budget.sections:
            async with db.session(read_only=True) as session:
                budget.sections[slug] = (
                    await session.scalars(sa.select(SyncedBlock).where(SyncedBlock.slug == slug))
                ).first()
        synced = budget.sections[slug]

    if synced is None:
        if ctx.editing:
            return Markup('<div class="kp-synced-placeholder">{}: <code>{}</code></div>').format(
                _("Synced section not found"),
                slug,
            )
        return Markup("")

    token = _ACTIVE_SYNCED_SLUGS.set(active | {slug})
    try:
        inner = await render_blocks(synced.blocks or [], editing=False)
    finally:
        _ACTIVE_SYNCED_SLUGS.reset(token)

    if ctx.editing:
        return Markup(
            '<div class="kp-synced-preview">'
            '<div class="kp-synced-badge">{} · <code>{}</code></div>'
            "{}"
            "</div>"
        ).format(synced.name, synced.slug, inner)
    return Markup('<div class="kp-synced-section" data-synced-slug="{}">{}</div>').format(
        synced.slug, inner
    )


def extra_components() -> tuple[Component, ...]:
    """Return the 5 additional built-in components (richtext, button, video, form, synced-block)."""
    return (
        Component(
            type="richtext",
            label=gettext_noop("Rich text"),
            category=gettext_noop("Content"),
            icon="richtext",
            description=gettext_noop(
                "Formatted text with headings, bold, italics, links, lists, and quotes."
            ),
            template="pages::blocks/richtext",
            props=(
                Prop(
                    name="body",
                    label=gettext_noop("Formatted content"),
                    kind="richtext",
                    default=gettext_noop(
                        "### Tell your story\n\n"
                        "Use **bold**, *italics*, `inline code`, and "
                        "[safe links](/pages/about).\n\n"
                        "- Crisp semantic HTML\n"
                        "- Zero raw HTML injection\n"
                        "- Easy to edit in the Studio"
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
            type="button",
            label=gettext_noop("Button group"),
            category=gettext_noop("Marketing"),
            icon="button",
            description=gettext_noop("Standalone primary and optional secondary action buttons."),
            template="pages::blocks/button",
            props=(
                Prop(
                    name="label",
                    label=gettext_noop("Button label"),
                    kind="text",
                    default=gettext_noop("Get started"),
                    required=True,
                ),
                Prop(name="url", label=gettext_noop("Button URL"), kind="url", default="#"),
                Prop(
                    name="style",
                    label=gettext_noop("Style"),
                    kind="select",
                    default="primary",
                    options=(
                        ("primary", gettext_noop("Primary")),
                        ("secondary", gettext_noop("Secondary")),
                        ("ghost", gettext_noop("Outline")),
                    ),
                ),
                Prop(
                    name="secondary_label",
                    label=gettext_noop("Second button"),
                    kind="text",
                    default="",
                ),
                Prop(
                    name="secondary_url",
                    label=gettext_noop("Second URL"),
                    kind="url",
                    default="",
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
        Component(
            type="video",
            label=gettext_noop("Video"),
            category=gettext_noop("Media"),
            icon="video",
            description=gettext_noop(
                "Privacy-enhanced YouTube, Vimeo, Loom, or direct MP4/WebM video."
            ),
            template="pages::blocks/video",
            props=(
                Prop(
                    name="url",
                    label=gettext_noop("Video URL"),
                    kind="url",
                    default="",
                    placeholder=gettext_noop("https://youtu.be/... or /videos/demo.mp4"),
                ),
                Prop(
                    name="title",
                    label=gettext_noop("Video title"),
                    kind="text",
                    default=gettext_noop("Embedded video"),
                ),
                Prop(name="caption", label=gettext_noop("Caption"), kind="text", default=""),
                Prop(
                    name="aspect",
                    label=gettext_noop("Aspect ratio"),
                    kind="select",
                    default="16-9",
                    options=(
                        ("16-9", gettext_noop("16:9 Wide")),
                        ("4-3", gettext_noop("4:3 Standard")),
                        ("1-1", gettext_noop("1:1 Square")),
                    ),
                ),
            ),
        ),
        Component(
            type="form",
            label=gettext_noop("Contact form"),
            category=gettext_noop("Marketing"),
            icon="form",
            description=gettext_noop("Contact or lead capture form with stored submissions."),
            template="pages::blocks/form",
            props=(
                Prop(
                    name="heading",
                    label=gettext_noop("Heading"),
                    kind="text",
                    default=gettext_noop("Get in touch"),
                ),
                Prop(
                    name="description",
                    label=gettext_noop("Description"),
                    kind="textarea",
                    default=gettext_noop("Send us a message and we will get back to you soon."),
                ),
                Prop(
                    name="submit_label",
                    label=gettext_noop("Submit label"),
                    kind="text",
                    default=gettext_noop("Send message"),
                    required=True,
                ),
                Prop(
                    name="success_message",
                    label=gettext_noop("Success message"),
                    kind="text",
                    default=gettext_noop("Thanks! Your message has been received."),
                ),
                Prop(
                    name="fields",
                    label=gettext_noop("Form fields"),
                    kind="items",
                    default=(
                        {
                            "name": "name",
                            "label": gettext_noop("Name"),
                            "kind": "text",
                            "required": True,
                        },
                        {
                            "name": "email",
                            "label": gettext_noop("Email"),
                            "kind": "email",
                            "required": True,
                        },
                        {
                            "name": "message",
                            "label": gettext_noop("Message"),
                            "kind": "textarea",
                            "required": True,
                        },
                    ),
                    item_fields=(
                        Prop(
                            name="name",
                            label=gettext_noop("Field key"),
                            default="field",
                            translate=False,
                        ),
                        Prop(
                            name="label", label=gettext_noop("Label"), default=gettext_noop("Field")
                        ),
                        Prop(
                            name="kind",
                            label=gettext_noop("Input type"),
                            kind="select",
                            default="text",
                            options=(
                                ("text", gettext_noop("Text")),
                                ("email", gettext_noop("Email")),
                                ("textarea", gettext_noop("Long text")),
                                ("select", gettext_noop("Dropdown")),
                            ),
                        ),
                        Prop(
                            name="options",
                            label=gettext_noop("Choices (comma-separated)"),
                            default="",
                        ),
                        Prop(
                            name="required",
                            label=gettext_noop("Required"),
                            kind="boolean",
                            default=False,
                        ),
                    ),
                ),
            ),
        ),
        Component(
            type="site-menu",
            label=gettext_noop("Menu"),
            category=gettext_noop("Layout"),
            icon="site-menu",
            description=gettext_noop(
                "Links across the site, with the brand's logo or name. Best in the site header."
            ),
            template="pages::blocks/menu",
            props=(
                Prop(
                    name="show_brand",
                    label=gettext_noop("Show the brand"),
                    kind="boolean",
                    default=True,
                ),
                Prop(
                    name="items",
                    label=gettext_noop("Menu links"),
                    kind="items",
                    default=({"label": gettext_noop("Home"), "url": "/"},),
                    item_fields=(
                        Prop(
                            name="label",
                            label=gettext_noop("Link text"),
                            default=gettext_noop("Link"),
                        ),
                        Prop(name="url", label=gettext_noop("Link URL"), kind="url", default=""),
                    ),
                ),
                Prop(
                    name="label",
                    label=gettext_noop("Name for screen readers"),
                    kind="text",
                    default="",
                ),
            ),
        ),
        Component(
            type="synced-block",
            label=gettext_noop("Synced section"),
            category=gettext_noop("Layout"),
            icon="synced",
            description=gettext_noop(
                "Embed a shared block group by slug; editing it updates every page."
            ),
            props=(
                Prop(
                    name="synced_slug",
                    label=gettext_noop("Synced section slug"),
                    kind="text",
                    default="",
                    placeholder=gettext_noop("announcement-banner"),
                ),
            ),
            render=_render_synced_block,
        ),
    )
