"""Routes for the Content Studio, public collections, feeds, and newsletter."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from operator import attrgetter

from karu.auth import Authenticate, via
from karu.i18n import SetLocale
from karu.middleware import CacheHeaders, PreventStaleDatabaseReads, SecurityHeaders
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu_pages.csp import PageSecurityHeaders

from karu_content.collections import Collection
from karu_content.handlers import (
    batch_restores,
    deletions,
    entries,
    entry_blocks,
    entry_issues,
    entry_previews,
    feeds,
    issue_dispatches,
    issue_trials,
    issues,
    public,
    public_forms,
    public_newsletter,
    publications,
    restores,
    sessions,
    snapshot_previews,
    snapshots,
    subscribers,
    tags,
)
from karu_content.middleware import RequireContentAccess, SignedNewsletterLink, signed_in_user
from karu_content.urls import login_address


def routes_at(
    editor_path: str,
    collections: Sequence[Collection],
    session: StartSession,
    *,
    enable_newsletter: bool,
    newsletter_path: str,
    subscribe_throttle: Throttle | None,
) -> Callable[[Router], None]:
    """Return a registrar callback mounting the Content Studio and public collection routes."""

    def register(router: Router) -> None:
        studio = router.prefix(editor_path).name("content.")
        studio.middleware(
            PageSecurityHeaders(editor=True),
            CacheHeaders(cache_control="no-store"),
            EncryptCookies(),
            session,
            via(signed_in_user).optional(),
            SetLocale(),
            ValidateCSRFToken(),
            PreventStaleDatabaseReads(),
        ).group(lambda r: _studio_routes(r, enable_newsletter=enable_newsletter))

        for collection in collections:
            col_group = router.prefix(collection.resolved_path).name(
                f"content.public.{collection.slug}."
            )
            col_group.middleware(
                PageSecurityHeaders(),
                SetLocale(),
            ).group(lambda r, col=collection: _collection_routes(r, col))

        if enable_newsletter:
            nl = router.prefix(newsletter_path).name("content.public.newsletter.")
            nl.middleware(
                PageSecurityHeaders(),
                SetLocale(),
            ).group(lambda r: _newsletter_routes(r, subscribe_throttle))

    return register


def _studio_routes(router: Router, *, enable_newsletter: bool) -> None:
    router.get("/login", sessions.create).name("login")
    # attempt_throttled() counts one address of an account, this one network's tries of all.
    router.post("/login", sessions.store).middleware(
        Throttle(20, 60, prefix="content_login", key_fn=attrgetter("ip_network"))
    ).name("login.store")
    router.post("/logout", sessions.destroy).name("logout")
    router.middleware(
        Authenticate(redirect_to=login_address),
        RequireContentAccess(),
    ).group(lambda r: _private_studio_routes(r, enable_newsletter=enable_newsletter))


def _private_studio_routes(router: Router, *, enable_newsletter: bool) -> None:
    router.get("/", entries.index).name("index")
    router.get("/session", sessions.show).name("session.show")
    router.get("/entries/new", entries.create).name("entries.create")
    router.post("/entries", entries.store).name("entries.store")
    router.get("/entries/{entry}/edit", entries.edit).name("entries.edit")
    router.post("/entries/{entry}", entries.update).name("entries.update")
    router.get("/entries/{entry}/delete", partial(deletions.show, kind="entry")).name(
        "entries.delete"
    )
    router.post("/entries/{entry}/delete", entries.destroy).name("entries.destroy")
    router.get("/entries/{entry}/preview", entry_previews.show).name("entry_previews.show")
    router.get("/entries/{entry}/blocks", entry_blocks.edit).name("entries.blocks.edit")
    router.put("/entries/{entry}/blocks", entry_blocks.update).name("entries.blocks.update")
    router.post("/entries/{entry}/snapshots", snapshots.store).name("entries.snapshots.store")
    router.post("/entries/{entry}/publish", publications.store).name("publications.store")
    router.post("/entries/{entry}/unpublish", publications.destroy).name("publications.destroy")

    router.get("/snapshots", snapshots.index).name("snapshots.index")
    router.post("/snapshots", snapshots.store).name("snapshots.store_all")
    router.post("/snapshots/batches/{batch}/restore", batch_restores.store).name(
        "batch_restores.store"
    )
    router.get("/snapshots/{snapshot}/preview", snapshot_previews.show).name(
        "snapshot_previews.show"
    )
    router.post("/snapshots/{snapshot}/restore", restores.store).name("restores.store")

    router.get("/tags", tags.index).name("tags.index")
    router.post("/tags", tags.store).name("tags.store")
    router.get("/tags/{tag}/delete", partial(deletions.show, kind="tag")).name("tags.delete")
    router.post("/tags/{tag}/delete", tags.destroy).name("tags.destroy")

    if enable_newsletter:
        router.post("/entries/{entry}/issue", entry_issues.store).name("entries.issues.store")
        router.get("/issues", issues.index).name("issues.index")
        router.get("/issues/new", issues.create).name("issues.create")
        router.post("/issues", issues.store).name("issues.store")
        router.get("/issues/{issue}", issues.show).name("issues.show")
        router.get("/issues/{issue}/edit", issues.edit).name("issues.edit")
        router.post("/issues/{issue}", issues.update).name("issues.update")
        router.get("/issues/{issue}/send", issue_dispatches.create).name("issues.confirm_send")
        router.post("/issues/{issue}/send", issue_dispatches.store).name("issues.send")
        router.post("/issues/{issue}/test", issue_trials.store).middleware(
            Throttle(10, 600, prefix="karu-content-test-send")
        ).name("issues.test")
        router.get("/issues/{issue}/delete", partial(deletions.show, kind="issue")).name(
            "issues.delete"
        )
        router.post("/issues/{issue}/delete", issues.destroy).name("issues.destroy")

        router.get("/subscribers", subscribers.index).name("subscribers.index")
        router.post("/subscribers", subscribers.store).name("subscribers.store")
        router.get(
            "/subscribers/{subscriber}/delete", partial(deletions.show, kind="subscriber")
        ).name("subscribers.delete")
        router.post("/subscribers/{subscriber}/delete", subscribers.destroy).name(
            "subscribers.destroy"
        )


def _collection_routes(router: Router, collection: Collection) -> None:
    if collection.feeds:
        router.shareable().get(
            "/rss.xml",
            partial(feeds.index, collection_slug=collection.slug),
        ).name("rss")
        router.shareable().get(
            "/atom.xml",
            partial(feeds.show, collection_slug=collection.slug),
        ).name("atom")
    router.post(
        "/_forms/{form_id}",
        partial(public_forms.store, collection_slug=collection.slug),
    ).name("forms.index")
    router.post(
        "/_forms/{form_id}/{slug}",
        partial(public_forms.store, collection_slug=collection.slug),
    ).name("forms.store")
    router.shareable().get(
        "/",
        partial(public.index, collection_slug=collection.slug),
    ).name("index")
    router.shareable().get(
        "/{slug}",
        partial(public.show, collection_slug=collection.slug),
    ).name("show")


def _newsletter_routes(router: Router, subscribe_throttle: Throttle | None) -> None:
    if subscribe_throttle is not None:
        router.middleware(subscribe_throttle).post("/subscribe", public_newsletter.store).name(
            "subscribe"
        )
    else:
        router.post("/subscribe", public_newsletter.store).name("subscribe")

    router.middleware(
        CacheHeaders(cache_control="no-store"),
        SecurityHeaders(
            content_security_policy=None,
            frame_options=None,
            referrer_policy="no-referrer",
            permissions_policy=None,
        ),
        SignedNewsletterLink(),
    ).group(_signed_newsletter_routes)


def _signed_newsletter_routes(router: Router) -> None:
    router.get("/confirm/{subscriber}", public_newsletter.show).name("confirm")
    router.post("/confirm/{subscriber}", public_newsletter.update).name("confirm.store")
    router.get("/unsubscribe/{subscriber}", public_newsletter.edit).name("unsubscribe")
    router.post("/unsubscribe/{subscriber}", public_newsletter.destroy).name("unsubscribe.store")
