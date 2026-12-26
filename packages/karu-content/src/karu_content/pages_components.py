"""Page Builder components contributed by ``karu-content`` via ``karu_pages.extend(r)``."""

from __future__ import annotations

from karu import db, services_of
from karu.i18n import gettext as _
from karu_pages import BlockContext, Component, Prop
from markupsafe import Markup

from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.urls import address, collection_index_url, entry_public_url


async def _render_content_feed(ctx: BlockContext) -> Markup:
    settings = services_of(Settings)
    col_slug = str(ctx.props.get("collection") or "").strip()
    collection = settings.collection(col_slug) or (
        settings.collections[0] if settings.collections else None
    )
    if collection is None:
        return Markup("")

    try:
        limit = max(1, min(20, int(ctx.props.get("limit") or 3)))
    except (TypeError, ValueError):
        limit = 3
    heading = str(ctx.props.get("heading") or collection.label).strip()

    from sqlalchemy.orm import defer

    async with db.session(read_only=True) as session:
        entries = list(
            (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection.slug)
                    .options(
                        defer(ContentEntry.body_markdown),
                        defer(ContentEntry.blocks),
                        defer(ContentEntry.fields),
                    )
                    .order_by(ContentEntry.published_at.desc(), ContentEntry.id.desc())
                    .limit(limit)
                )
            ).all()
        )

    items_html: list[Markup] = []
    for entry in entries:
        url = entry_public_url(entry, collection) or "#"
        date_str = entry.published_at.strftime("%b %d, %Y") if entry.published_at else ""
        summary_html = (
            Markup('<p class="kc-feed-summary">{}</p>').format(entry.summary)
            if entry.summary
            else Markup("")
        )
        items_html.append(
            Markup(
                '<article class="kc-feed-card">'
                '<h3><a href="{}">{}</a></h3>'
                '<div class="kc-feed-meta">{}</div>'
                "{}"
                "</article>"
            ).format(url, entry.title, date_str, summary_html)
        )

    if not items_html:
        body = Markup('<p class="kc-feed-empty">{}</p>').format(
            _("No published entries in {label} yet.").format(label=collection.label)
        )
    else:
        body = Markup('<div class="kc-feed-grid">{}</div>').format(Markup("").join(items_html))

    more_url = collection_index_url(collection)
    return Markup(
        '<section class="kc-block-feed">'
        '<div class="kc-feed-head"><h2>{}</h2><a href="{}">{}</a></div>'
        "{}"
        "</section>"
    ).format(heading, more_url, _("View all"), body)


def _render_newsletter_signup(ctx: BlockContext) -> Markup:
    settings = services_of(Settings)
    if not settings.enable_newsletter:
        return Markup("")
    heading = str(ctx.props.get("heading") or _("Subscribe to the newsletter")).strip()
    description = str(
        ctx.props.get("description") or _("Get new updates delivered straight to your inbox.")
    ).strip()
    button_label = str(ctx.props.get("button_label") or _("Subscribe")).strip()
    action = address("public.newsletter.subscribe")
    return Markup(
        '<section class="kc-block-newsletter">'
        "<h2>{}</h2>"
        "<p>{}</p>"
        '<form method="post" action="{}" class="kc-newsletter-form">'
        '<input type="email" name="email" required placeholder="{}" aria-label="{}">'
        '<input type="text" name="name" placeholder="{}" aria-label="{}">'
        '<input type="text" name="website" tabindex="-1" autocomplete="off" class="kc-hp" '
        'aria-hidden="true">'
        '<button type="submit">{}</button>'
        "</form>"
        "</section>"
    ).format(
        heading,
        description,
        action,
        _("you@example.com"),
        _("Email address"),
        _("Name (optional)"),
        _("Name"),
        button_label,
    )


def content_page_components(
    collection_options: tuple[tuple[str, str], ...],
) -> tuple[Component, ...]:
    """Return ``content-feed`` and ``newsletter-signup`` components for ``karu-pages``."""
    default_col = collection_options[0][0] if collection_options else "articles"
    return (
        Component(
            type="content-feed",
            label="Content Feed",
            category="Content",
            icon="list",
            props=(
                Prop("heading", "Heading", kind="text", default="Latest updates"),
                Prop(
                    "collection",
                    "Collection",
                    kind="select",
                    default=default_col,
                    options=collection_options or (("articles", "Articles"),),
                ),
                Prop("limit", "Items to show", kind="number", default=3, min_value=1, max_value=20),
            ),
            render=_render_content_feed,
            cache=False,
        ),
        Component(
            type="newsletter-signup",
            label="Newsletter Signup",
            category="Content",
            icon="mail",
            props=(
                Prop("heading", "Heading", kind="text", default="Subscribe to the newsletter"),
                Prop(
                    "description",
                    "Description",
                    kind="textarea",
                    default="Get new updates delivered straight to your inbox.",
                ),
                Prop("button_label", "Button label", kind="text", default="Subscribe"),
            ),
            render=_render_newsletter_signup,
            cache=True,
        ),
    )
