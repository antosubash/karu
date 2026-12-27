"""Page Builder components contributed by ``karu-content`` via ``karu_pages.extend(r)``."""

from __future__ import annotations

from urllib.parse import urlencode

from karu import db, services_of
from karu.i18n import format_date
from karu.i18n import gettext as _
from karu_pages import BlockContext, Component, Prop
from markupsafe import Markup

from karu_content.languages import listing_locale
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
    heading = str(ctx.props.get("heading") or _(collection.label)).strip()

    from sqlalchemy.orm import defer

    async with db.session(read_only=True) as session:
        language = await listing_locale(session, collection.slug, ctx.locale)
        entries = list(
            (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection.slug, locale=language)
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
        date_str = format_date(entry.published_at) if entry.published_at else ""
        summary_html = (
            Markup('<p class="kp-card-body">{}</p>').format(entry.summary)
            if entry.summary
            else Markup("")
        )
        items_html.append(
            Markup(
                '<article class="kp-card kc-feed-card">'
                '<h3 class="kp-card-title"><a href="{}">{}</a></h3>'
                '<p class="kp-card-body">{}</p>'
                "{}"
                "</article>"
            ).format(url, entry.title, date_str, summary_html)
        )

    if not items_html:
        body = Markup('<p class="kp-card-body">{}</p>').format(
            _("No published entries in {label} yet.").format(label=_(collection.label))
        )
    else:
        body = Markup('<div class="kp-cards-grid kp-cols-{}">{}</div>').format(
            min(len(items_html), 3), Markup("").join(items_html)
        )

    more_url = collection_index_url(collection)
    if language:
        more_url = f"{more_url}?{urlencode({'locale': language})}"
    return Markup(
        '<section class="kp-block kp-container kp-cards kc-block-feed">'
        '<h2 class="kp-h2 kp-cards-heading">{}</h2>'
        "{}"
        '<p><a class="kp-card-link" href="{}">{} '
        '<span class="kp-card-arrow" aria-hidden="true"></span></a></p>'
        "</section>"
    ).format(heading, body, more_url, _("View all"))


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
    # The classes of the builder's contact form, which hide the spam trap in every direction.
    return Markup(
        '<section class="kp-form-block kc-block-newsletter">'
        '<h2 class="kp-form-heading">{heading}</h2>'
        '<p class="kp-form-desc">{description}</p>'
        '<form class="kp-public-form" method="post" action="{action}">'
        '<div class="kp-hp-field" aria-hidden="true">'
        '<input type="text" name="website" tabindex="-1" autocomplete="off">'
        "</div>"
        '<div class="kp-form-field">'
        '<input type="email" name="email" required autocomplete="email" '
        'placeholder="{email_hint}" aria-label="{email_label}">'
        "</div>"
        '<div class="kp-form-field">'
        '<input type="text" name="name" autocomplete="name" '
        'placeholder="{name_hint}" aria-label="{name_label}">'
        "</div>"
        '<button class="kp-btn kp-btn-primary" type="submit">{button}</button>'
        "</form>"
        "</section>"
    ).format(
        heading=heading,
        description=description,
        action=action,
        email_hint=_("you@example.com"),
        email_label=_("Email address"),
        name_hint=_("Name (optional)"),
        name_label=_("Name"),
        button=button_label,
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
