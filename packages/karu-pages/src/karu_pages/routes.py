"""Routes for the visual page builder and optional public page serving."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from operator import attrgetter

from karu.auth import Authenticate, via
from karu.i18n import SetLocale
from karu.middleware import (
    CacheHeaders,
    PreventStaleDatabaseReads,
    SecurityHeaders,
    ValidateSignature,
)
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

from karu_pages.handlers import (
    batch_restores,
    block_previews,
    chrome,
    copies,
    exports,
    form_submissions,
    forms,
    homepages,
    imports,
    media,
    menus,
    pages,
    previews,
    public,
    public_media,
    public_previews,
    publications,
    redirects,
    restores,
    sessions,
    share_links,
    sitemaps,
    snapshot_previews,
    snapshots,
    synced_blocks,
)
from karu_pages.middleware import RequireEditorAccess, signed_in_user
from karu_pages.settings import DEFAULT_ALLOWED_EMBED_HOSTS
from karu_pages.urls import login_address


def _frame_src(allowed_embed_hosts: Sequence[str]) -> str:
    hosts = sorted(
        {
            f"https://{host.strip().lower()}"
            for host in allowed_embed_hosts
            if host and host.strip() and " " not in host and ";" not in host
        }
    )
    return "frame-src " + " ".join(hosts) if hosts else "frame-src 'none'"


def _editor_csp(allowed_embed_hosts: Sequence[str]) -> str:
    return (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' https: http: data:; media-src 'self' https: http:; "
        f"{_frame_src(allowed_embed_hosts)}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def _public_csp(allowed_embed_hosts: Sequence[str]) -> str:
    return (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' https: http: data:; media-src 'self' https: http:; "
        f"{_frame_src(allowed_embed_hosts)}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'"
    )


def routes_at(
    editor_path: str,
    public_path: str | None,
    session: StartSession,
    *,
    mount_homepage: bool = False,
    enable_sitemap: bool = True,
    allowed_embed_hosts: Sequence[str] = DEFAULT_ALLOWED_EMBED_HOSTS,
) -> Callable[[Router], None]:
    """Return a registrar callback mounting the builder and optional public pages."""
    editor_csp = _editor_csp(allowed_embed_hosts)
    public_csp = _public_csp(allowed_embed_hosts)

    def register(router: Router) -> None:
        builder = router.prefix(editor_path).name("pages.").error_views("pages")
        builder.middleware(
            SecurityHeaders(frame_options="DENY", content_security_policy=editor_csp),
            CacheHeaders(cache_control="no-store"),
            EncryptCookies(),
            session,
            via(signed_in_user).optional(),
            SetLocale(),
            ValidateCSRFToken(),
            PreventStaleDatabaseReads(),
        ).group(_builder_routes)

        if public_path is not None:
            mounted = router.prefix(public_path).name("pages.public.")
            mounted.middleware(
                SecurityHeaders(content_security_policy=public_csp),
            ).group(lambda r: _public_routes(r, enable_sitemap=enable_sitemap))

        if mount_homepage:
            router.name("pages.public.").shareable().middleware(
                SecurityHeaders(content_security_policy=public_csp),
                SetLocale(),
            ).group(lambda r: r.get("/", homepages.show).name("homepage"))

    return register


def _builder_routes(router: Router) -> None:
    router.get("/login", sessions.create).name("login")
    # attempt_throttled() counts one address of an account, this one network's tries of all, also
    # those of someone who is signed in.
    router.post("/login", sessions.store).middleware(
        Throttle(20, 60, prefix="pages_login", key_fn=attrgetter("ip_network"))
    ).name("login.store")
    router.post("/logout", sessions.destroy).name("logout")
    router.middleware(
        Authenticate(redirect_to=login_address),
        RequireEditorAccess(),
    ).group(_private_builder_routes)


def _private_builder_routes(router: Router) -> None:
    """Every builder route sits behind Authenticate + RequireEditorAccess."""
    router.get("/", pages.index).name("index")
    router.get("/session", sessions.show).name("session.show")
    router.get("/new", pages.create).name("create")
    router.post("/new", pages.store).name("store")
    router.get("/export", exports.index).name("exports.index")
    router.get("/import", imports.create).name("imports.create")
    router.post("/import", imports.store).name("imports.store")
    router.get("/media", media.index).name("media.index")
    router.post("/media", media.store).name("media.store")
    router.get("/media/{media}/file", media.show).name("media.show")
    router.post("/media/{media}/delete", media.destroy).name("media.destroy")
    router.get("/synced-blocks", synced_blocks.index).name("synced_blocks.index")
    router.get("/synced-blocks/new", synced_blocks.create).name("synced_blocks.create")
    router.post("/synced-blocks/new", synced_blocks.store).name("synced_blocks.store")
    router.get("/synced-blocks/{synced_block}/edit", synced_blocks.edit).name("synced_blocks.edit")
    router.put("/synced-blocks/{synced_block}", synced_blocks.update).name("synced_blocks.update")
    router.post("/synced-blocks/{synced_block}/delete", synced_blocks.destroy).name(
        "synced_blocks.destroy"
    )
    router.get("/menus", menus.index).name("menus.index")
    router.get("/menus/new", menus.create).name("menus.create")
    router.post("/menus/new", menus.store).name("menus.store")
    router.get("/menus/{menu}/edit", menus.edit).name("menus.edit")
    router.put("/menus/{menu}", menus.update).name("menus.update")
    router.post("/menus/{menu}/delete", menus.destroy).name("menus.destroy")
    router.get("/chrome", chrome.index).name("chrome.index")
    router.get("/chrome/new", chrome.create).name("chrome.create")
    router.post("/chrome/new", chrome.store).name("chrome.store")
    router.get("/chrome/{chrome}/edit", chrome.edit).name("chrome.edit")
    router.put("/chrome/{chrome}", chrome.update).name("chrome.update")
    router.post("/chrome/{chrome}/delete", chrome.destroy).name("chrome.destroy")
    router.get("/redirects", redirects.index).name("redirects.index")
    router.post("/redirects", redirects.store).name("redirects.store")
    router.post("/redirects/{redirect}/delete", redirects.destroy).name("redirects.destroy")
    router.get("/submissions", form_submissions.index).name("form_submissions.index")
    router.post("/submissions/{submission}/delete", form_submissions.destroy).name(
        "form_submissions.destroy"
    )
    router.get("/snapshots", snapshots.index).name("snapshots.index")
    router.post("/snapshots", snapshots.store).name("snapshots.store_all")
    router.post("/snapshots/batches/{batch}/restore", batch_restores.store).name(
        "batch_restores.store"
    )
    router.get("/snapshots/{snapshot}/preview", snapshot_previews.show).name(
        "snapshot_previews.show"
    )
    router.post("/snapshots/{snapshot}/restore", restores.store).name("restores.store")
    router.post("/render", previews.store).name("previews.store")
    router.post("/render-block", block_previews.store).name("block_previews.store")
    router.get("/{page}/edit", pages.edit).name("edit")
    router.put("/{page}", pages.update).name("update")
    router.get("/{page}/export", exports.show).name("exports.show")
    router.post("/{page}/snapshots", snapshots.store).name("snapshots.store")
    router.post("/{page}/share-preview", share_links.store).name("share_links.store")
    router.get("/{page}/preview", previews.show).name("previews.show")
    router.post("/{page}/publish", publications.store).name("publications.store")
    router.post("/{page}/unpublish", publications.destroy).name("publications.destroy")
    router.post("/{page}/duplicate", copies.store).name("copies.store")
    router.post("/{page}/delete", pages.destroy).name("destroy")


def _public_routes(router: Router, *, enable_sitemap: bool) -> None:
    if enable_sitemap:
        router.get("/sitemap.xml", sitemaps.show).name("sitemap")
    router.get("/_media/{media}", public_media.show).name("media.show")
    router.middleware(ValidateSignature(), SetLocale()).group(
        lambda r: r.get("/_preview/{page}", public_previews.show).name("preview.show")
    )
    # No session and no CSRF token: see ``karu_pages.forms``.
    router.middleware(SetLocale()).group(
        lambda r: r.post("/_forms/{form_id}/{slug:path}", forms.store).name("forms.store")
    )
    # Pages are the same for every visitor, so they set no cookie and caches can share them.
    router.shareable().middleware(SetLocale()).group(
        lambda r: r.get("/{slug:path}", public.show).name("show")
    )
