"""Per-App InertiaManager, safe location validation, and HTML/JSON response rendering."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from markupsafe import Markup

from karu._internal.json import html_safe_json_dumps
from karu._internal.scope import UnitScope, current_unit, require_unit
from karu.head.head import Head, HeadConfig
from karu.i18n import current_locale
from karu.inertia.devtools import DevToolsRecorder
from karu.inertia.page import INERTIA_FLASH_KEY, Page, resolve_page_dict, split_csv_header
from karu.inertia.props import AlwaysProp, once
from karu.inertia.ssr import SSRClient
from karu.view.assets import VendorAssets
from karu.view.engine import ViewEngine
from karu.vite.vite import Vite
from karu.web.redirect import encode_location
from karu.web.response import Response, json_response, redirect
from karu.web.response import html as html_response

if TYPE_CHECKING:
    from karu.config.models import InertiaConfig
    from karu.i18n import Translations
    from karu.web.request import Request

__all__ = [
    "INERTIA_SHARED_EXTRA_KEY",
    "InertiaManager",
    "validate_inertia_location",
]

INERTIA_SHARED_EXTRA_KEY = "karu_inertia_shared"
_HEAD_PROP = "head"  # what the client's `serverHead: true` option reads
_ELEMENT_NAME_RE = re.compile(r"^<([a-z]+)")
_HEAD_KEY_RE = re.compile(r"""^<[^>]*?\sdata-inertia=["']([^"']*)["']""")


class _RenderableMarkup(Markup):
    """Markup usable both directly (`{{ inertia_body }}`) and called (`{{ inertia_body() }}`)."""

    def __call__(self) -> _RenderableMarkup:
        return self


def validate_inertia_location(url: str) -> str:
    """Validate an X-Inertia-Location target against control chars and dangerous schemes.

    Returns it percent-encoded, ready for the header.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("Inertia location URL must be a non-empty string.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ValueError("Inertia location URL must not contain control characters.")
    stripped = url.strip()
    if not stripped or stripped.startswith(("//", "\\\\", "/\\", "\\/")):
        raise ValueError(f"Unsafe Inertia location URL: {url!r}.")
    try:
        parsed = urlsplit(stripped)
    except ValueError as exc:
        raise ValueError(f"Invalid Inertia location URL: {url!r}.") from exc
    if parsed.scheme:
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"Disallowed Inertia location scheme: {parsed.scheme!r}.")
        if not parsed.netloc or "\\" in parsed.netloc:
            raise ValueError(f"Invalid Inertia location authority: {url!r}.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Inertia location URL must not include userinfo.")
        return encode_location(stripped)
    if parsed.netloc or not stripped.startswith("/"):
        raise ValueError(f"Relative Inertia location must start with '/': {url!r}.")
    return encode_location(stripped)


def _keyed_head_tags(head: Head) -> list[str]:
    """Render ``head`` with the keys Inertia's client uses to replace the tags on later visits."""
    return [
        _ELEMENT_NAME_RE.sub(rf'<\1 data-inertia="server-head-{index}"', tag)
        for index, tag in enumerate(head.tags())
    ]


def _head_key(tag: str) -> str | None:
    match = _HEAD_KEY_RE.match(tag)
    return match[1] if match is not None else None


def _merge_head(tags: list[str], ssr_tags: tuple[str, ...]) -> Markup:
    """Join the page's head with what SSR rendered, which wins where both have the same tag.

    SSR repeats our tags, with the app's own title format applied.
    """
    rendered = {_head_key(tag): tag for tag in ssr_tags}
    ours = [rendered.get(_head_key(tag), tag) for tag in tags]
    added = [tag for tag in ssr_tags if tag not in ours]
    if any(tag.lower().startswith("<title") for tag in added):
        ours = [tag for tag in ours if not tag.startswith("<title")]
    return _RenderableMarkup("\n".join([*ours, *added]))


def _reject_head_prop(props: Mapping[str, Any]) -> None:
    # The client adds this prop's strings to the document as markup, so it must stay Karu's.
    if _HEAD_PROP in props:
        raise ValueError(
            f"The Inertia prop {_HEAD_PROP!r} is reserved for the page's head tags: rename yours, "
            "or pass head=Head(...) to set the tags."
        )


def location_response(url: str, request: Request | None = None) -> Response:
    """Return 409 X-Inertia-Location for XHR visits or 303 redirect for full visits."""
    safe_url = validate_inertia_location(url)
    if request is None:
        unit = current_unit()
        request = unit.request if unit is not None else None
    if request is None or not request.is_inertia:
        return redirect(safe_url, status=303).with_vary("X-Inertia")
    request.set_reason("inertia-location")
    return (
        Response(status=409, body=b"")
        .with_header("X-Inertia-Location", safe_url)
        .with_vary("X-Inertia")
    )


def _holds_other_catalog(unit: UnitScope | None, key: str) -> bool:
    """Whether the browser got messages in another language since those of ``key``.

    After partial reloads it lists the keys of both, but it only has the messages it got last.
    """
    if unit is None or unit.request is None:
        return False
    held = split_csv_header(unit.request.headers.get("x-inertia-except-once-props", ""))
    return any(k.startswith("i18n:") and k != key for k in held)


class InertiaManager:
    """Per-App Inertia v3 state and rendering coordinator with zero global mutable state."""

    def __init__(
        self,
        views: ViewEngine,
        vite: Vite,
        head_config: HeadConfig,
        cfg: InertiaConfig,
        *,
        vendor_assets: VendorAssets | None = None,
        version_fn: Callable[[], str] | None = None,
        ssr_client: SSRClient | None = None,
        devtools: DevToolsRecorder | None = None,
        error_component: str = "Error",
        app_env: str = "production",
        logger: Any = None,
        translations: Translations | None = None,
    ) -> None:
        self.views = views
        self.vite = vite
        self.head_config = head_config
        self.cfg = cfg
        self.vendor_assets = vendor_assets
        self._version_fn = version_fn
        self.ssr_client = ssr_client
        self.devtools = (
            devtools
            if devtools is not None
            else DevToolsRecorder(allowed_hosts=cfg.devtools_hosts, app_env=app_env)
        )
        self.error_component = error_component
        self.app_env = app_env
        self._logger = logger
        self.shared: dict[str, Any] = {}
        #: The app's languages; when set, every page receives the ``i18n`` prop.
        self.translations = translations

    def version(self) -> str:
        """Return the current asset version string."""
        if self._version_fn is not None:
            return str(self._version_fn())
        return self.vite.version()

    def share(self, key: str, value: Any) -> None:
        """Register an app-scoped shared Inertia prop."""
        self.shared[key] = value

    def share_request(self, key: str, value: Any) -> None:
        """Register a request-scoped shared Inertia prop on the active UnitScope."""
        unit = require_unit("inertia.share_request")
        existing = unit.get_extra(INERTIA_SHARED_EXTRA_KEY)
        if not isinstance(existing, dict):
            existing = {}
            unit.set_extra(INERTIA_SHARED_EXTRA_KEY, existing)
        existing[key] = value

    def _merged_shared(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        unit = current_unit()
        if self.translations is not None:
            key, payload = self.translations.frontend(current_locale())
            merged["i18n"] = once(lambda: payload, key=key, fresh=_holds_other_catalog(unit, key))
        merged.update(self.shared)
        if unit is not None:
            req_shared = unit.get_extra(INERTIA_SHARED_EXTRA_KEY)
            if isinstance(req_shared, Mapping):
                merged.update(req_shared)
        return merged

    def flash(self, key: str, value: Any, *, request: Request | None = None) -> None:
        """Flash a single key/value pair into the active session under _inertia_flash."""
        if request is None:
            request = require_unit("inertia.flash").request
        sess = getattr(request, "session", None)
        if sess is None or not callable(getattr(sess, "flash", None)):
            raise RuntimeError("inertia.flash() requires an active session on the request.")
        current = sess.get(INERTIA_FLASH_KEY) if callable(getattr(sess, "get", None)) else None
        bucket = dict(current) if isinstance(current, Mapping) else {}
        bucket[key] = value
        sess.flash(INERTIA_FLASH_KEY, bucket)

    def location(self, url: str, *, request: Request | None = None) -> Response:
        """Return 409 X-Inertia-Location for XHR visits or 303 redirect for full visits."""
        return location_response(url, request)

    async def render(
        self,
        request: Request,
        component: str,
        props: Mapping[str, Any] | None = None,
        *,
        status: int = 200,
        head: Head | None = None,
        view_data: Mapping[str, Any] | None = None,
    ) -> Response:
        """Build a Page from arguments and render it as Inertia JSON or initial HTML."""
        page = Page(
            component=component,
            props=dict(props) if props is not None else {},
            status=status,
            head=head,
            view_data=dict(view_data) if view_data is not None else {},
        )
        return await self.render_page(request, page)

    async def render_page(self, request: Request, page: Page) -> Response:
        """Render a Page descriptor as an Inertia v3 XHR JSON payload or initial HTML view."""
        head_obj = page.head if page.head is not None else Head(self.head_config)
        head_tags = _keyed_head_tags(head_obj)
        shared = self._merged_shared()
        _reject_head_prop(shared)
        _reject_head_prop(page.props)
        page_dict = await resolve_page_dict(
            page,
            request,
            shared_props={**shared, _HEAD_PROP: AlwaysProp(head_tags)},
            default_version=self.version(),
            default_encrypt_history=self.cfg.encrypt_history,
        )
        if request.is_inertia:
            self._record_visit(request, page, page_dict)
            return (
                json_response(page_dict, status=page.status)
                .with_header("X-Inertia", "true")
                .with_vary("X-Inertia")
            )

        ssr_res = None
        if self.ssr_client is not None and not page.without_ssr:
            ssr_res = await self.ssr_client.render(page_dict)

        safe_json = html_safe_json_dumps(page_dict)
        page_script = _RenderableMarkup(
            f'<script data-page="app" type="application/json">{safe_json}</script>'
        )
        if ssr_res is not None and ssr_res.is_full_root:
            inertia_body = _RenderableMarkup(ssr_res.body)
        else:
            ssr_body = ssr_res.body if ssr_res is not None else ""
            inertia_body = _RenderableMarkup(f'{page_script}<div id="app">{ssr_body}</div>')

        vendor_fn = (
            self.vendor_assets.asset_url
            if self.vendor_assets is not None
            else _missing_vendor_asset
        )
        context: dict[str, Any] = dict(page.view_data)
        context.update(
            {
                "page": page_dict,
                "inertia_head": _merge_head(head_tags, ssr_res.head if ssr_res is not None else ()),
                "inertia_body": inertia_body,
                "inertia_page_script": page_script,
                "head": head_obj,
                "vite": self.vite.tags,
                "vite_react_refresh": self.vite.react_refresh,
                "vendor_asset": vendor_fn,
            }
        )
        root_view = page.root_view or self.cfg.root_view
        rendered_html = self.views.render(root_view, context)
        self._record_visit(request, page, page_dict, ssr_used=ssr_res is not None)
        return html_response(rendered_html, status=page.status).with_vary("X-Inertia")

    def _record_visit(
        self, request: Request, page: Page, page_dict: Mapping[str, Any], *, ssr_used: bool = False
    ) -> None:
        self.devtools.record(
            host=request.host,
            method=request.method,
            url=page_dict["url"],
            component=page.component,
            status=page.status,
            is_xhr=request.is_inertia,
            props_keys=tuple(page_dict["props"]),
            ssr_used=ssr_used,
        )


def _missing_vendor_asset(ns: str, rel_path: str) -> str:
    raise FileNotFoundError(f"Vendor asset not configured: {ns}::{rel_path}")


def build_inertia_manager(app: Any) -> InertiaManager:
    """Construct an InertiaManager wired to app's views, vite, head_config, and options."""
    cfg = app.config.inertia
    opt_ver = app.options.inertia_version
    version_fn: Callable[[], str]
    if callable(opt_ver):
        version_fn = opt_ver
    elif isinstance(opt_ver, str):
        version_fn = lambda: opt_ver  # noqa: E731
    else:
        version_fn = app.vite.version
    opt_ssr = app.options.inertia_ssr
    if opt_ssr is False:
        ssr_client: SSRClient | None = None
    elif opt_ssr is not None:
        ssr_client = opt_ssr
    elif cfg.ssr_enabled:
        ssr_client = SSRClient(cfg.ssr_url, timeout=cfg.ssr_timeout, logger=app.logger)
    else:
        ssr_client = None
    devtools = DevToolsRecorder(allowed_hosts=cfg.devtools_hosts, app_env=app.config.app.env)
    return InertiaManager(
        app.views,
        app.vite,
        app.head_config,
        cfg,
        vendor_assets=app.vendor_assets,
        version_fn=version_fn,
        ssr_client=ssr_client,
        devtools=devtools,
        app_env=app.config.app.env,
        logger=app.logger,
        translations=app.translations if app.translations.enabled else None,
    )
