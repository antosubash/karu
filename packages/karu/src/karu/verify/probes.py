"""Live ASGI failure-mode probes across guest, verified, and unverified actors."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from karu.auth import MustVerifyEmail
from karu.verify._stream_probe import (
    DEFAULT_PROBE_TIMEOUT as _DEFAULT_PROBE_TIMEOUT,
)
from karu.verify._stream_probe import (
    is_skipped_uri as _is_skipped_uri,
)
from karu.verify._stream_probe import (
    probe_status as _probe_status,
)
from karu.verify._stream_probe import (
    probe_stream_request as _probe_stream_request,
)
from karu.verify.static import WRITE_METHODS, CompiledRouteInfo
from karu.verify.types import VerifyReport

if TYPE_CHECKING:
    from karu.testing.client import TestClient

__all__ = ["run_probes", "seed_probe_users"]

_PARAM_RE = re.compile(r"\{([^}:]+)(?::[^}]+)?\}")
_RAW_TEMPLATE_RE = re.compile(r"(\{\{[^}]+\}\}|\{%[^%]+%\})")
_SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>.*?</script>", flags=re.DOTALL | re.IGNORECASE)
_BAD_PARAM_VALUES: tuple[str, ...] = ("999999999", "nonexistent-id-xyz")


class _LinkExtractor(HTMLParser):
    """Extract internal link, form, stylesheet, image, and script URLs from HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "a" and (href := attr_map.get("href")):
            self.links.append(("link", href))
        elif tag == "form" and (action := attr_map.get("action")):
            self.links.append(("form-action", action))
        elif tag == "link" and (href := attr_map.get("href")):
            rel = (attr_map.get("rel") or "").lower()
            if "preconnect" not in rel and "dns-prefetch" not in rel:
                self.links.append((f"link[{rel or 'href'}]", href))
        elif tag in ("img", "script") and (src := attr_map.get("src")):
            self.links.append((tag, src))


def _is_internal_path(url: str) -> str | None:
    if not url or url.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    parsed = urlparse(url)
    if (parsed.scheme or parsed.netloc) and parsed.netloc not in ("localhost", "127.0.0.1"):
        return None
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return path if path.startswith("/") else None


def _has_params(uri: str) -> bool:
    return bool(_PARAM_RE.search(uri))


def _fill_params(uri: str, value: str) -> str:
    return _PARAM_RE.sub(value, uri)


def _inspect_html(
    uri: str,
    text: str,
    discovered: dict[str, set[tuple[str, str]]],
    report: VerifyReport,
) -> None:
    body_no_script = _SCRIPT_TAG_RE.sub("", text)
    if _RAW_TEMPLATE_RE.search(body_no_script):
        report.add(
            "error",
            "template-leak",
            f"GET {uri}",
            "Rendered HTML contains raw template syntax ({{ or {%).",
        )
    parser = _LinkExtractor()
    parser.feed(text)
    for kind, raw_url in parser.links:
        internal = _is_internal_path(raw_url)
        if internal:
            discovered.setdefault(internal, set()).add((uri, kind))


async def seed_probe_users(client: TestClient) -> tuple[Any | None, Any | None]:
    """Create a verified (and if ``MustVerifyEmail``, unverified) user via ``ModelUsers``."""
    users = getattr(client.app, "users", None)
    if users is None:
        return None, None
    try:
        import sqlalchemy as sa

        from karu.auth import ModelUsers
    except ImportError:
        return None, None
    if not isinstance(users, ModelUsers):
        return None, None

    model_cls = users.model
    email_field = users.email_field
    password_field = users.password_field
    password_hash = await client.app.hasher.make("VerifyPass123!")

    def _build_kwargs(email: str, *, verified: bool) -> dict[str, Any]:
        mapper = sa.inspect(model_cls)
        kwargs: dict[str, Any] = {}
        for col in mapper.columns:
            key = col.key
            if key == email_field:
                kwargs[key] = email
            elif key == "name":
                kwargs[key] = "Verify User" if verified else "Unverified User"
            elif key == password_field:
                kwargs[key] = password_hash
            elif key == "email_verified_at":
                kwargs[key] = client.app.clock.now() if verified else None
        return kwargs

    verified_user: Any | None = None
    unverified_user: Any | None = None
    try:
        async with client.app.db.session() as session:
            verified_user = model_cls(**_build_kwargs("verify-user@example.com", verified=True))
            session.add(verified_user)
            if issubclass(model_cls, MustVerifyEmail):
                unverified_user = model_cls(
                    **_build_kwargs("unverified-user@example.com", verified=False)
                )
                session.add(unverified_user)
            await session.flush()
    except Exception:
        return None, None
    return verified_user, unverified_user


async def _get_csrf_token(client: TestClient, routes: list[CompiledRouteInfo]) -> str | None:
    if tok := client.cookies.get("XSRF-TOKEN"):
        return tok
    if any(r.uri == "/api/auth/csrf" for r in routes):
        resp = await client.get("/api/auth/csrf")
        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                data = None
            if isinstance(data, dict) and (tok := data.get("token") or data.get("csrf_token")):
                return str(tok)
    await client.get("/")
    return client.cookies.get("XSRF-TOKEN")


async def _probe_guest_gets(
    client: TestClient,
    routes: list[CompiledRouteInfo],
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> tuple[dict[str, set[tuple[str, str]]], list[str]]:
    discovered: dict[str, set[tuple[str, str]]] = {}
    html_paths: list[str] = []
    for info in routes:
        if (
            _is_skipped_uri(info.uri, skip_uris)
            or "GET" not in info.methods
            or _has_params(info.uri)
        ):
            continue
        report.checks_run += 1
        resp = await _probe_stream_request(client, "GET", info.uri)
        if resp.timed_out:
            report.add(
                "error",
                "probe-timeout",
                f"GET {info.uri}",
                f"Guest GET timed out after {_DEFAULT_PROBE_TIMEOUT:.1f}s.",
            )
        elif resp.status_code >= 500:
            report.add(
                "error",
                "server-error",
                f"GET {info.uri}",
                f"Guest GET returned HTTP {resp.status_code}.",
            )
        elif resp.status_code == 200 and "text/html" in resp.content_type.lower():
            if not info.is_internal:
                html_paths.append(info.uri)
            _inspect_html(info.uri, resp.text, discovered, report)
    return discovered, html_paths


async def _probe_auth_enforcement(
    client: TestClient,
    routes: list[CompiledRouteInfo],
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> None:
    for info in routes:
        if info.is_internal or _is_skipped_uri(info.uri, skip_uris) or not info.requires_auth:
            continue
        target_uri = _fill_params(info.uri, "1") if _has_params(info.uri) else info.uri
        method = "GET" if "GET" in info.methods else info.methods[0]
        report.checks_run += 1
        status_code, timed_out = await _probe_status(
            client, method, target_uri, headers={"Accept": "application/json"}
        )
        if timed_out:
            report.add(
                "error",
                "probe-timeout",
                f"{method} {info.uri}",
                f"Protected route timed out after {_DEFAULT_PROBE_TIMEOUT:.1f}s for guest.",
            )
        elif status_code >= 500:
            report.add(
                "error",
                "auth-probe-500",
                f"{method} {info.uri}",
                f"Protected route crashed ({status_code}) for guest.",
            )
        elif 200 <= status_code < 300:
            report.add(
                "error",
                "auth-bypass",
                f"{method} {info.uri}",
                f"Protected route returned HTTP {status_code} to unauthenticated guest.",
            )


async def _probe_authenticated_and_unverified(
    client: TestClient,
    routes: list[CompiledRouteInfo],
    verified_user: Any | None,
    unverified_user: Any | None,
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> dict[str, set[tuple[str, str]]]:
    authed_links: dict[str, set[tuple[str, str]]] = {}
    if verified_user is not None:
        with client.acting_as(verified_user):
            for info in routes:
                if (
                    info.is_internal
                    or _is_skipped_uri(info.uri, skip_uris)
                    or "GET" not in info.methods
                    or _has_params(info.uri)
                ):
                    continue
                report.checks_run += 1
                resp = await _probe_stream_request(client, "GET", info.uri)
                if resp.timed_out:
                    report.add(
                        "error",
                        "probe-timeout",
                        f"GET {info.uri}",
                        f"Authenticated GET timed out after {_DEFAULT_PROBE_TIMEOUT:.1f}s.",
                    )
                elif resp.status_code >= 500:
                    report.add(
                        "error",
                        "authed-server-error",
                        f"GET {info.uri}",
                        f"Authenticated GET returned HTTP {resp.status_code}.",
                    )
                elif info.is_guest_only and 200 <= resp.status_code < 300:
                    report.add(
                        "error",
                        "guest-only-bypass",
                        f"GET {info.uri}",
                        f"RedirectIfAuthenticated route returned {resp.status_code} "
                        "to signed-in user.",
                    )
                elif resp.status_code == 200 and "text/html" in resp.content_type.lower():
                    _inspect_html(info.uri, resp.text, authed_links, report)

    if unverified_user is not None:
        with client.acting_as(unverified_user):
            for info in routes:
                if (
                    info.is_internal
                    or _is_skipped_uri(info.uri, skip_uris)
                    or not info.requires_verified
                ):
                    continue
                target_uri = _fill_params(info.uri, "1") if _has_params(info.uri) else info.uri
                method = "GET" if "GET" in info.methods else info.methods[0]
                report.checks_run += 1
                status_code, timed_out = await _probe_status(
                    client, method, target_uri, headers={"Accept": "application/json"}
                )
                if timed_out:
                    report.add(
                        "error",
                        "probe-timeout",
                        f"{method} {info.uri}",
                        f"RequireVerifiedEmail route timed out after "
                        f"{_DEFAULT_PROBE_TIMEOUT:.1f}s.",
                    )
                elif status_code >= 500:
                    report.add(
                        "error",
                        "unverified-500",
                        f"{method} {info.uri}",
                        f"RequireVerifiedEmail route crashed ({status_code}).",
                    )
                elif 200 <= status_code < 300:
                    report.add(
                        "error",
                        "unverified-bypass",
                        f"{method} {info.uri}",
                        f"RequireVerifiedEmail route returned {status_code} to unverified user.",
                    )
    return authed_links


async def _probe_discovered_links(
    client: TestClient,
    guest_links: dict[str, set[tuple[str, str]]],
    authed_links: dict[str, set[tuple[str, str]]],
    verified_user: Any | None,
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> None:
    actor_batches: tuple[tuple[str, dict[str, set[tuple[str, str]]], Any | None], ...] = (
        ("guest", guest_links, None),
        ("verified_user", authed_links, verified_user),
    )
    for actor_name, link_map, act_user in actor_batches:
        if act_user is None and actor_name != "guest":
            continue
        for target_url, sources in sorted(link_map.items()):
            if _is_skipped_uri(target_url, skip_uris):
                continue
            non_form = [(s, k) for s, k in sources if k != "form-action"]
            if not non_form:
                continue
            report.checks_run += 1
            if act_user is not None:
                with client.acting_as(act_user):
                    resp = await _probe_stream_request(client, "GET", target_url)
            else:
                resp = await _probe_stream_request(client, "GET", target_url)
            if resp.timed_out:
                src_list = ", ".join(f"{s} ({k})" for s, k in sorted(non_form))
                report.add(
                    "error",
                    "probe-timeout",
                    f"GET {target_url}",
                    f"Timed out after {_DEFAULT_PROBE_TIMEOUT:.1f}s as {actor_name} "
                    f"(from {src_list}).",
                )
            elif resp.status_code == 404 or resp.status_code >= 500:
                src_list = ", ".join(f"{s} ({k})" for s, k in sorted(non_form))
                report.add(
                    "error",
                    "broken-link-or-asset",
                    f"GET {target_url}",
                    f"Returned HTTP {resp.status_code} as {actor_name} (from {src_list}).",
                )


async def _probe_csrf_and_boundaries(
    client: TestClient,
    routes: list[CompiledRouteInfo],
    verified_user: Any | None,
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> None:
    # 1. Missing-CSRF probes on state-changing routes with ValidateCSRFToken
    for info in routes:
        if info.is_internal or _is_skipped_uri(info.uri, skip_uris) or not info.has_csrf:
            continue
        writes = [m for m in info.methods if m in WRITE_METHODS]
        if not writes:
            continue
        method = writes[0]
        target_uri = _fill_params(info.uri, "1") if _has_params(info.uri) else info.uri
        report.checks_run += 1
        resp = await client.request(method, target_uri, json={})
        if resp.status_code >= 500:
            report.add(
                "error",
                "csrf-probe-500",
                f"{method} {info.uri}",
                f"Missing-CSRF probe crashed ({resp.status_code}).",
            )
        elif resp.status_code not in (302, 303, 401, 403, 404, 419, 429):
            report.add(
                "error",
                "csrf-bypass",
                f"{method} {info.uri}",
                f"Route accepted request without CSRF token (HTTP {resp.status_code}).",
            )

    # 2. Parameter boundary probes (nonexistent int & non-numeric string)
    for info in routes:
        if (
            info.is_internal
            or _is_skipped_uri(info.uri, skip_uris)
            or "GET" not in info.methods
            or not _has_params(info.uri)
        ):
            continue
        for bad in _BAD_PARAM_VALUES:
            probe_uri = _fill_params(info.uri, bad)
            report.checks_run += 1
            if info.requires_auth and verified_user is not None:
                with client.acting_as(verified_user):
                    param_resp = await _probe_stream_request(
                        client, "GET", probe_uri, headers={"Accept": "application/json"}
                    )
            else:
                param_resp = await _probe_stream_request(
                    client, "GET", probe_uri, headers={"Accept": "application/json"}
                )
            if param_resp.timed_out:
                report.add(
                    "error",
                    "probe-timeout",
                    f"GET {probe_uri}",
                    f"Parameterized route timed out after {_DEFAULT_PROBE_TIMEOUT:.1f}s "
                    f"on value {bad!r}.",
                )
            elif param_resp.status_code >= 500:
                report.add(
                    "error",
                    "param-boundary-500",
                    f"GET {probe_uri}",
                    f"Parameterized route crashed ({param_resp.status_code}) on value {bad!r}.",
                )

    # 3. Empty & malformed JSON payload robustness (refreshing CSRF token across session rotations)
    for info in routes:
        if info.is_internal or _is_skipped_uri(info.uri, skip_uris):
            continue
        writes = [m for m in info.methods if m in ("POST", "PUT", "PATCH")]
        if not writes:
            continue
        method = writes[0]
        target_uri = _fill_params(info.uri, "1") if _has_params(info.uri) else info.uri
        use_authed = info.requires_auth and verified_user is not None
        actor = "verified_user" if use_authed else "guest"

        headers: dict[str, str] = {"Accept": "application/json"}
        if info.has_csrf and (csrf_token := await _get_csrf_token(client, routes)):
            headers["X-CSRF-TOKEN"] = csrf_token

        report.checks_run += 1
        if use_authed:
            with client.acting_as(verified_user):
                resp_empty = await client.request(method, target_uri, json={}, headers=headers)
        else:
            resp_empty = await client.request(method, target_uri, json={}, headers=headers)
        if resp_empty.status_code >= 500:
            report.add(
                "error",
                "empty-payload-500",
                f"{method} {info.uri}",
                f"Empty JSON payload {{}} caused HTTP {resp_empty.status_code} as {actor}.",
            )

        bad_headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if info.has_csrf and (csrf_token := await _get_csrf_token(client, routes)):
            bad_headers["X-CSRF-TOKEN"] = csrf_token

        report.checks_run += 1
        if use_authed:
            with client.acting_as(verified_user):
                resp_bad = await client.request(
                    method, target_uri, content=b"{not-valid-json", headers=bad_headers
                )
        else:
            resp_bad = await client.request(
                method, target_uri, content=b"{not-valid-json", headers=bad_headers
            )
        if resp_bad.status_code >= 500:
            report.add(
                "error",
                "malformed-json-500",
                f"{method} {info.uri}",
                f"Malformed JSON payload caused HTTP {resp_bad.status_code} as {actor}.",
            )


async def run_probes(
    client: TestClient,
    routes: list[CompiledRouteInfo],
    report: VerifyReport,
    *,
    skip_uris: tuple[str, ...] = (),
) -> list[str]:
    """Execute all built-in ASGI failure-mode probes and return discovered HTML GET paths."""
    verified_user, unverified_user = await seed_probe_users(client)
    if verified_user is not None:
        report.seeded_actors.append("verified_user")
    if unverified_user is not None:
        report.seeded_actors.append("unverified_user")

    guest_links, html_paths = await _probe_guest_gets(client, routes, report, skip_uris=skip_uris)
    await _probe_auth_enforcement(client, routes, report, skip_uris=skip_uris)
    authed_links = await _probe_authenticated_and_unverified(
        client, routes, verified_user, unverified_user, report, skip_uris=skip_uris
    )
    await _probe_discovered_links(
        client, guest_links, authed_links, verified_user, report, skip_uris=skip_uris
    )
    await _probe_csrf_and_boundaries(client, routes, verified_user, report, skip_uris=skip_uris)
    return html_paths
