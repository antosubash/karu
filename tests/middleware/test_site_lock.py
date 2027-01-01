"""Tests for SiteLock middleware: staging/pre-launch site-wide password gate."""

from __future__ import annotations

import pytest

from karu import Options, Routes, SecretStr
from karu.brand import Brand
from karu.middleware import SiteLock
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.settings import Setting
from karu.testing import TestClient
from karu.web import Request, Response, json_response, text


def _routes(r):
    async def home(req: Request) -> Response:
        return text("Welcome home")

    async def dashboard(req: Request) -> Response:
        return text(f"Dashboard:{req.query_params.get('tab', 'main')}")

    async def submit(req: Request) -> Response:
        return text("Submitted")

    r.get("/", home)
    r.get("/dashboard", dashboard)
    r.post("/submit", submit)


def _api_routes(r):
    async def items(req: Request) -> Response:
        return json_response({"items": [1, 2, 3]})

    r.get("/items", items)


def _options_with_lock(lock: SiteLock, *, web_sessions: bool = False, **extra) -> Options:
    def _mw(stacks):
        stacks.global_.prepend(lock)
        if web_sessions:
            stacks.web.append(EncryptCookies(), StartSession(), ValidateCSRFToken())

    return Options(
        routes=Routes(web=_routes, api=_api_routes),
        middleware=_mw,
        brand=Brand(name="Northstar Preview"),
        **extra,
    )


def test_constructor_validation() -> None:
    with pytest.raises(ValueError, match="at most one"):
        SiteLock(password="a", password_hash="b")
    with pytest.raises(ValueError, match="at most one"):
        SiteLock(password="a", setting_key="site.lock")
    with pytest.raises(ValueError, match="setting_key"):
        SiteLock(setting_key="   ")
    with pytest.raises(ValueError, match="cookie_max_age"):
        SiteLock(password="a", cookie_max_age=0)
    with pytest.raises(ValueError, match="max_attempts"):
        SiteLock(password="a", max_attempts=0)
    with pytest.raises(ValueError, match="decay_seconds"):
        SiteLock(password="a", decay_seconds=0)
    with pytest.raises(ValueError, match="unlock_path"):
        SiteLock(password="a", unlock_path="/")
    with pytest.raises(ValueError, match="Invalid cookie name"):
        SiteLock(password="a", cookie_name="bad cookie")


async def test_off_by_default_and_disabled_pass_through() -> None:
    for lock in (
        SiteLock(),
        SiteLock(password=""),
        SiteLock(password=SecretStr("")),
        SiteLock(password="secret", enabled=False),
        SiteLock(password="secret", enabled=lambda _req: False),
    ):
        async with TestClient(_options_with_lock(lock)) as client:
            res = await client.get("/")
            assert res.status_code == 200
            assert res.text == "Welcome home"


async def test_enabled_true_without_secret_fails_closed() -> None:
    async with TestClient(_options_with_lock(SiteLock(enabled=True))) as client:
        locked = await client.as_browser().get("/")
        assert locked.status_code == 403
        assert "Site locked" in locked.text

        attempt = await client.unlock_site("anything")
        assert attempt.status_code == 422

        still_locked = await client.get("/")
        assert still_locked.status_code == 403


async def test_locked_browser_json_and_inertia_responses() -> None:
    lock = SiteLock(password=SecretStr("staging-pass"), message="Private beta preview.")
    async with TestClient(_options_with_lock(lock)) as client:
        # Browser GET receives 403 mobile-first HTML unlock page with security headers.
        with client.as_browser():
            res = await client.get("/dashboard?tab=metrics")
            assert res.status_code == 403
            assert res.headers["cache-control"] == "no-store"
            assert res.headers["x-frame-options"] == "DENY"
            assert res.headers["referrer-policy"] == "no-referrer"
            assert "noindex" in res.headers["x-robots-tag"]
            assert '<meta name="robots" content="noindex, nofollow">' in res.text
            assert (
                'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"'
                in res.text
            )
            assert "/_karu/theme.css" in res.text
            assert "Northstar Preview" in res.text
            assert "Private beta preview." in res.text
            assert 'name="next" value="/dashboard?tab=metrics"' in res.text
            assert "min-height:3rem" in res.text
            assert "font-size:1rem" in res.text

            # Browser HEAD returns 403 with empty body.
            head = await client.head("/dashboard")
            assert head.status_code == 403
            assert head.content == b""

            # Locked POST to an app route does not reach the handler.
            post_locked = await client.post("/submit")
            assert post_locked.status_code == 403
            assert "Submitted" not in post_locked.text

        # JSON / API requests receive 403 JSON with no-store.
        api_res = await client.get("/api/items")
        assert api_res.status_code == 403
        assert api_res.headers["cache-control"] == "no-store"
        assert api_res.json() == {"error": "Site is locked."}

        accept_json = await client.get("/dashboard", headers={"Accept": "application/json"})
        assert accept_json.status_code == 403
        assert accept_json.json() == {"error": "Site is locked."}

        # Inertia requests receive 409 with X-Inertia-Location pointing to the unlock URL.
        inertia_res = await client.get("/dashboard?tab=metrics", headers={"X-Inertia": "true"})
        assert inertia_res.status_code == 409
        assert inertia_res.headers["cache-control"] == "no-store"
        assert (
            inertia_res.headers["x-inertia-location"]
            == "/_site_lock?next=%2Fdashboard%3Ftab%3Dmetrics"
        )


async def test_exempt_paths_pass_through() -> None:
    async def root(req: Request) -> Response:
        return text("Locked")

    async def public_status(req: Request) -> Response:
        return text("OK")

    async def ready(req: Request) -> Response:
        return text("Ready")

    lock = SiteLock(password="secret", exempt_paths=("/up", "/ready", "/_karu/", "/public/*"))
    options = Options(
        routes=Routes(
            web=lambda r: (
                r.get("/", root),
                r.get("/ready", ready),
                r.get("/public/status", public_status),
            )
        ),
        middleware=lambda s: s.global_.prepend(lock),
    )
    async with TestClient(options) as client:
        assert (await client.get("/up")).status_code == 200
        assert (await client.get("/ready")).status_code == 200
        theme = await client.get("/_karu/theme.css")
        assert theme.status_code == 200
        assert "--karu-accent" in theme.text
        kolam = await client.get("/_karu/kolam.svg")
        assert kolam.status_code == 200
        pub = await client.get("/public/status")
        assert pub.status_code == 200
        assert pub.text == "OK"
        assert (await client.get("/")).status_code == 403


async def test_unlock_flow_plaintext_and_same_origin_enforcement() -> None:
    lock = SiteLock(password="let-me-in")
    async with TestClient(_options_with_lock(lock, web_sessions=True)) as client:
        with client.as_browser():
            # GET /_site_lock returns 200 directly.
            page = await client.get("/_site_lock?next=/dashboard")
            assert page.status_code == 200
            assert 'name="next" value="/dashboard"' in page.text

            # Unsupported method returns 405.
            method_res = await client.delete("/_site_lock")
            assert method_res.status_code == 405
            assert "POST" in method_res.headers["allow"]

            # POST without Origin / Sec-Fetch-Site / Referer is rejected (403).
            no_origin = await client.post("/_site_lock", data={"password": "let-me-in"})
            assert no_origin.status_code == 403

            # Cross-site Sec-Fetch-Site is rejected (403).
            cross_site = await client.post(
                "/_site_lock",
                data={"password": "let-me-in"},
                headers={"Sec-Fetch-Site": "cross-site", "Origin": "http://localhost"},
            )
            assert cross_site.status_code == 403

            # Foreign Origin is rejected (403).
            foreign_origin = await client.post(
                "/_site_lock",
                data={"password": "let-me-in"},
                headers={"Origin": "https://evil.example"},
            )
            assert foreign_origin.status_code == 403

            # Same-origin Referer fallback works when Sec-Fetch-Site & Origin are absent.
            via_referer = await client.post(
                "/_site_lock",
                data={"password": "let-me-in", "next": "/dashboard?tab=ok"},
                headers={"Referer": "http://localhost/_site_lock"},
            )
            assert via_referer.status_code == 303
            assert via_referer.headers["location"] == "/dashboard?tab=ok"

            # Cookie is encrypted, HttpOnly, SameSite=Lax, and does not leak plaintext secret.
            set_cookie = via_referer.headers["set-cookie"]
            assert "karu_site_lock=" in set_cookie
            assert "HttpOnly" in set_cookie
            assert "SameSite=Lax" in set_cookie
            assert "let-me-in" not in set_cookie

            # Subsequent requests pass through cleanly.
            dash = await client.get("/dashboard?tab=ok")
            assert dash.status_code == 200
            assert dash.text == "Dashboard:ok"

            # Already-unlocked GET /_site_lock redirects safely to next.
            already = await client.get("/_site_lock?next=/dashboard")
            assert already.status_code == 302
            assert already.headers["location"] == "/dashboard"


async def test_unlock_flow_with_argon2_password_hash() -> None:
    holder: dict[str, str] = {"hash": ""}
    lock = SiteLock(password_hash=lambda _req: holder["hash"])
    async with TestClient(_options_with_lock(lock)) as client:
        holder["hash"] = await client.app.hasher.make("hashed-staging-secret")

        assert (await client.get("/")).status_code == 403
        bad = await client.unlock_site("wrong-password")
        assert bad.status_code == 422

        good = await client.unlock_site("hashed-staging-secret", next_url="/dashboard")
        assert good.status_code == 303
        assert good.headers["location"] == "/dashboard"
        assert (await client.get("/")).status_code == 200


async def test_wrong_password_and_rate_limiting() -> None:
    lock = SiteLock(password="correct-pass", max_attempts=2, decay_seconds=60)
    async with TestClient(_options_with_lock(lock)) as client:
        first = await client.unlock_site("wrong-1")
        assert first.status_code == 422
        assert 'role="alert"' in first.text
        assert 'aria-invalid="true"' in first.text

        second = await client.unlock_site("wrong-2")
        assert second.status_code == 422

        # Third attempt within decay window is throttled with 429 + Retry-After.
        third = await client.unlock_site("correct-pass")
        assert third.status_code == 429
        assert int(third.headers["retry-after"]) >= 1
        assert "Too many attempts" in third.text

        # After decay_seconds elapses, unlocking succeeds.
        client.travel(61)
        ok = await client.unlock_site("correct-pass")
        assert ok.status_code == 303
        assert (await client.get("/")).status_code == 200


async def test_password_rotation_and_cookie_expiry_invalidate_unlock() -> None:
    state = {"secret": "v1-secret"}
    lock = SiteLock(password=lambda _req: state["secret"], cookie_max_age=300)
    async with TestClient(_options_with_lock(lock)) as client:
        assert (await client.unlock_site("v1-secret")).status_code == 303
        assert (await client.get("/")).status_code == 200

        # Tampered cookie is rejected.
        saved_cookie = client.cookies["karu_site_lock"]
        client.clear_cookies()
        client.set_cookie("karu_site_lock", "tampered-value")
        assert (await client.get("/")).status_code == 403
        client.clear_cookies()
        client.set_cookie("karu_site_lock", saved_cookie)
        assert (await client.get("/")).status_code == 200

        # Rotating the active password immediately invalidates existing unlock cookies.
        state["secret"] = "v2-secret"
        assert (await client.get("/")).status_code == 403

        # Unlocking with the new password works, and expires server-side after cookie_max_age.
        client.clear_cookies()
        assert (await client.unlock_site("v2-secret")).status_code == 303
        assert (await client.get("/")).status_code == 200
        raw_v2 = client.cookies["karu_site_lock"]
        client.travel(301)
        # Re-inject raw cookie to prove server-side timestamp check rejects replayed cookies.
        client.clear_cookies()
        client.set_cookie("karu_site_lock", raw_v2)
        assert (await client.get("/")).status_code == 403


async def test_open_redirect_attempts_fall_back_to_root() -> None:
    lock = SiteLock(password="secret")
    async with TestClient(_options_with_lock(lock)) as client:
        for evil in (
            "https://evil.example/phish",
            "//evil.example/phish",
            "/\\evil.example",
            "/_site_lock",
            "javascript:alert(1)",
        ):
            client.clear_cookies()
            res = await client.unlock_site("secret", next_url=evil)
            assert res.status_code == 303
            assert res.headers["location"] == "/"


async def test_setting_key_runtime_toggle_and_rotation() -> None:
    lock = SiteLock(setting_key="site_lock.password")
    options = _options_with_lock(
        lock,
        settings=(Setting("site_lock.password", ""),),
    )
    async with TestClient(options) as client:
        # Empty setting -> site is open.
        assert (await client.get("/")).status_code == 200

        # Set plaintext password in runtime settings -> site locks.
        async with client.scope():
            await client.app.settings.set("site_lock.password", "preview-1")
        assert (await client.get("/")).status_code == 403
        assert (await client.unlock_site("preview-1")).status_code == 303
        assert (await client.get("/")).status_code == 200

        # Rotate to an Argon2 hash in runtime settings -> old cookie invalidated.
        hashed = await client.app.hasher.make("preview-2")
        async with client.scope():
            await client.app.settings.set("site_lock.password", hashed)
        assert (await client.get("/")).status_code == 403
        assert (await client.unlock_site("preview-2")).status_code == 303
        assert (await client.get("/")).status_code == 200

        # Clear setting -> site opens again.
        client.clear_cookies()
        async with client.scope():
            await client.app.settings.set("site_lock.password", "")
        assert (await client.get("/")).status_code == 200


async def test_exempt_paths_exact_root_and_rejects_dotdot_traversal() -> None:
    from karu.middleware.site_lock import _is_exempt

    # "/" is an exact match, never a prefix match that unlocks the whole site.
    assert _is_exempt("/", ("/",))
    assert not _is_exempt("/admin", ("/",))
    assert not _is_exempt("/dashboard", ("/",))

    # Any ".." segment is rejected even when starting with an exempt prefix or glob.
    assert not _is_exempt("/_karu/../admin", ("/_karu/",))
    assert not _is_exempt("/public/../admin", ("/public/*",))
    assert not _is_exempt("/public/../secret", ("/public/",))

    # Entries without leading slash or with surrounding whitespace are normalized.
    assert _is_exempt("/health", (" health ",))

    async def landing(req: Request) -> Response:
        return text("Public landing")

    async def admin(req: Request) -> Response:
        return text("Admin panel")

    lock = SiteLock(password="secret", exempt_paths=("/", "/_karu/", "/public/*"))
    options = Options(
        routes=Routes(web=lambda r: (r.get("/", landing), r.get("/admin", admin))),
        middleware=lambda s: s.global_.prepend(lock),
    )
    async with TestClient(options) as client:
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/admin")).status_code == 403


async def test_malformed_origin_and_origin_null_handling() -> None:
    lock = SiteLock(password="let-me-in", max_attempts=10)
    async with TestClient(_options_with_lock(lock)) as client:
        with client.as_browser():
            # Malformed Origin header must fail closed with 403, never crash with 500.
            bad_origin = await client.post(
                "/_site_lock",
                data={"password": "let-me-in"},
                headers={"Origin": "http://[invalid"},
            )
            assert bad_origin.status_code == 403

            bad_origin_with_fetch = await client.post(
                "/_site_lock",
                data={"password": "let-me-in"},
                headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://[invalid"},
            )
            assert bad_origin_with_fetch.status_code == 403

            # Origin: null without Sec-Fetch-Site: same-origin is rejected (403).
            null_only = await client.post(
                "/_site_lock",
                data={"password": "let-me-in"},
                headers={"Origin": "null"},
            )
            assert null_only.status_code == 403

            # Sec-Fetch-Site: same-origin + Origin: null (no-referrer browser POST) passes.
            null_same_origin = await client.post(
                "/_site_lock",
                data={"password": "let-me-in", "next": " /_site_lock "},
                headers={"Sec-Fetch-Site": "same-origin", "Origin": "null"},
            )
            assert null_same_origin.status_code == 303
            assert null_same_origin.headers["location"] == "/"


async def test_oversized_plaintext_password_rejected() -> None:
    lock = SiteLock(password="short-secret")
    async with TestClient(_options_with_lock(lock)) as client:
        res = await client.unlock_site("a" * 2048)
        assert res.status_code == 422
