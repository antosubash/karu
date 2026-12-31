"""Tests for TOTP two-factor authentication, QR codes, and password confirmation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import Options, Routes
from karu._internal.json import encode_json
from karu.auth import (
    Authenticate,
    ModelUsers,
    RecoveryCodesGenerated,
    RecoveryCodeUsed,
    RequirePassword,
    TwoFactorChallenged,
    TwoFactorCredentials,
    TwoFactorDisabled,
    TwoFactorEnabled,
    TwoFactorFailed,
    TwoFactorThrottled,
    challenged_user,
    complete_two_factor_challenge,
    confirm_password,
    confirm_two_factor,
    disable_two_factor,
    enable_two_factor,
    generate_two_factor_credentials,
    has_two_factor,
    pending_two_factor_setup,
    regenerate_recovery_codes,
    user,
    verify_two_factor,
)
from karu.auth._qrcode import qr_matrix, render_qr_svg
from karu.auth._totp import decode_secret, encode_secret, generate_secret, match_totp, totp_code_at
from karu.crypt import Encrypter, generate_key
from karu.migrate.migration import Migration
from karu.routing import Router
from karu.schema import Blueprint
from karu.testing import TestClient
from karu.web import Request, Response, json_response, redirect


class _Base(DeclarativeBase):
    pass


class _TFUser(_Base):
    __tablename__ = "tf_accounts"

    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(sa.String(255), unique=True, nullable=False)
    password: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    _remember_token: Mapped[str | None] = mapped_column(
        "remember_token", sa.String(255), nullable=True
    )
    two_factor_credentials_col: Mapped[str | None] = mapped_column(
        "two_factor_credentials", sa.Text, nullable=True
    )

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self._remember_token

    def set_remember_token(self, token: str | None) -> None:
        self._remember_token = token

    def two_factor_account(self) -> str:
        return self.email

    def two_factor_credentials(self) -> TwoFactorCredentials | None:
        if not self.two_factor_credentials_col:
            return None
        from karu._internal.scope import require_app

        encrypter = require_app("_TFUser").encrypter
        assert encrypter is not None
        return TwoFactorCredentials.decrypt(encrypter, self.two_factor_credentials_col)


async def _create_tf_accounts(schema: Any) -> None:
    def _table(bp: Blueprint) -> None:
        bp.id()
        bp.string("email").unique()
        bp.string("password")
        bp.string("remember_token").nullable()
        bp.text("two_factor_credentials").nullable()

    await schema.create("tf_accounts", _table)


_MIGRATIONS = [Migration(name="0001_create_tf_accounts", up=_create_tf_accounts)]


def _env() -> dict[str, str]:
    return {
        "APP_ENV": "testing",
        "APP_KEY": generate_key(),
        "DB_CONNECTION": "sqlite",
        "DB_DATABASE": ":memory:",
        "SESSION_DRIVER": "memory",
        "CACHE_DRIVER": "memory",
    }


def test_totp_roundtrip_and_drift_window() -> None:
    secret = generate_secret()
    b32 = encode_secret(secret)
    assert decode_secret(b32) == secret

    base = datetime(2026, 6, 1, 12, 0, 15, tzinfo=UTC)
    code = totp_code_at(secret, base)
    assert len(code) == 6 and code.isdigit()
    assert match_totp(secret, code, at=base) is not None
    assert match_totp(secret, code, at=base + timedelta(seconds=30)) is not None
    assert match_totp(secret, code, at=base - timedelta(seconds=30)) is not None
    assert match_totp(secret, code, at=base + timedelta(seconds=90)) is None
    assert match_totp(secret, "abcdef", at=base) is None


def test_credentials_replay_protection_redaction_and_json_refusal() -> None:
    t0 = datetime(2026, 6, 1, 12, 0, 15, tzinfo=UTC)
    creds = generate_two_factor_credentials(at=t0)
    assert len(creds.recovery_codes()) == 8
    assert "TwoFactorCredentials(" in repr(creds)
    for rc in creds.recovery_codes():
        assert rc not in repr(creds)
        assert rc not in str(creds)

    with pytest.raises(TypeError):
        encode_json({"creds": creds})

    # TOTP replay protection: same step rejected after first use, next step accepted.
    code0 = creds.current_code(t0)
    assert creds.consume(code0, at=t0) == "authenticator"
    assert creds.consume(code0, at=t0) is None
    t1 = t0 + timedelta(seconds=30)
    code1 = creds.current_code(t1)
    assert creds.consume(code1, at=t1) == "authenticator"

    # Recovery code: single-use, case-insensitive.
    first_rc = creds.recovery_codes()[0]
    assert creds.consume(first_rc.upper(), at=t1) == "recovery"
    assert creds.consume(first_rc, at=t1) is None
    assert len(creds.recovery_codes()) == 7

    # Encrypt / decrypt roundtrip.
    enc = Encrypter(generate_key())
    payload = creds.encrypt(enc)
    restored = TwoFactorCredentials.decrypt(enc, payload)
    assert restored.recovery_codes() == creds.recovery_codes()
    assert restored.payload == payload


def test_qr_code_svg_renders_valid_svg() -> None:
    uri = (
        "otpauth://totp/Karu:ada%40example.com?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=Karu"
    )
    matrix = qr_matrix(uri)
    size = len(matrix)
    assert size >= 29  # >= version 1 (21) + 2 * 4 quiet zone
    # Quiet zone border is all False (white).
    assert all(not cell for cell in matrix[0])
    assert all(not cell for cell in matrix[-1])
    svg = render_qr_svg(uri)
    assert svg.startswith("<svg ")
    assert svg.endswith("</svg>")
    assert 'shape-rendering="crispEdges"' in svg
    assert 'width="' in svg


@pytest.mark.asyncio
async def test_password_confirmation_middleware_and_helper() -> None:
    from karu.session import EncryptCookies, StartSession

    users = ModelUsers(_TFUser)

    def web_routes(r: Router) -> None:
        def _web(w: Router) -> None:
            async def show_confirm(req: Request) -> Response:
                return json_response({"page": "confirm"})

            async def do_confirm(req: Request) -> Response:
                data = await req.json()
                ok = await confirm_password(req, str(data.get("password", "")))
                return json_response({"confirmed": ok}, status=200 if ok else 422)

            async def secret(req: Request) -> Response:
                return json_response({"ok": True})

            w.get("/confirm-password", show_confirm).name("password.confirm")
            w.post("/confirm-password", do_confirm).middleware(Authenticate())
            w.get("/secret", secret).middleware(
                Authenticate(), RequirePassword(within=timedelta(minutes=5))
            )

        r.middleware(EncryptCookies(), StartSession()).group(_web)

    options = Options(routes=Routes(web=web_routes), users=users, migrations=_MIGRATIONS)
    async with TestClient(options, env=_env()) as client:
        await client.app.migrator().run()
        hashed = await client.app.hasher.make("secret-pass")
        async with client.scope():
            u = await users.create(email="ada@example.com", password=hashed)

        # Guest gets 401.
        (await client.get("/secret")).assert_unauthorized()

        # Authenticated but unconfirmed: JSON gets 423, browser redirects to password.confirm.
        with client.acting_as(u):
            (await client.get("/secret", headers={"accept": "application/json"})).assert_status(423)
            with client.as_browser():
                (await client.get("/secret")).assert_redirect("/confirm-password")

            # Wrong password fails.
            (
                await client.without_csrf().post(
                    "/confirm-password", json={"password": "wrong-pass"}
                )
            ).assert_status(422)

            # Right password confirms and grants access.
            (
                await client.without_csrf().post(
                    "/confirm-password", json={"password": "secret-pass"}
                )
            ).assert_ok()
            (await client.get("/secret")).assert_ok()

            # Traveling past `within` expires confirmation.
            client.travel(timedelta(minutes=6))
            (await client.get("/secret", headers={"accept": "application/json"})).assert_status(423)

            # TestClient.password_confirmed() grants access inside the block, not after exiting.
            with client.password_confirmed():
                (await client.get("/secret")).assert_ok()
            (await client.get("/secret", headers={"accept": "application/json"})).assert_status(423)


@pytest.mark.asyncio
async def test_two_factor_setup_login_challenge_recovery_and_disable() -> None:
    users = ModelUsers(_TFUser)
    events_seen: list[Any] = []

    def web_routes(r: Router) -> None:
        async def login(req: Request) -> Response:
            data = await req.json()
            found = await req.app.session_guard.attempt_throttled(
                req,
                str(data["email"]),
                str(data["password"]),
                remember=bool(data.get("remember", False)),
            )
            if found is None:
                return json_response({"error": "invalid"}, status=422)
            return json_response({"user": found.auth_id()})

        async def show_challenge(req: Request) -> Response:
            u = await challenged_user(req)
            return json_response({"challenged": u.auth_id() if u is not None else None})

        async def complete_challenge(req: Request) -> Response:
            data = await req.json()
            u = await complete_two_factor_challenge(req, str(data["code"]))
            return json_response({"user": u.auth_id()})

        async def enable(req: Request) -> Response:
            await enable_two_factor(req)
            return redirect("/settings/two-factor")

        async def show_setup(req: Request) -> Response:
            setup = await pending_two_factor_setup(req)
            return json_response(
                {
                    "secret": setup.secret if setup else None,
                    "svg": setup.qr_code_svg() if setup else None,
                }
            )

        async def confirm(req: Request) -> Response:
            data = await req.json()
            updated = await confirm_two_factor(req, str(data["code"]))
            creds = updated.two_factor_credentials()
            return json_response({"codes": creds.recovery_codes() if creds else []})

        async def regen(req: Request) -> Response:
            updated = await regenerate_recovery_codes(req)
            creds = updated.two_factor_credentials()
            return json_response({"codes": creds.recovery_codes() if creds else []})

        async def disable(req: Request) -> Response:
            await disable_two_factor(req)
            return json_response({"disabled": True})

        async def me(req: Request) -> Response:
            u = user()
            return json_response({"user": u.auth_id() if u else None})

        def _web(w: Router) -> None:
            w.post("/login", login)
            w.get("/two-factor-challenge", show_challenge).name("two-factor.challenge")
            w.post("/two-factor-challenge", complete_challenge)
            w.get("/me", me).middleware(Authenticate())
            w.post("/settings/two-factor", enable).middleware(Authenticate(), RequirePassword())
            w.get("/settings/two-factor", show_setup).middleware(Authenticate(), RequirePassword())
            w.post("/settings/two-factor/confirm", confirm).middleware(
                Authenticate(), RequirePassword()
            )
            w.post("/settings/two-factor/recovery-codes", regen).middleware(
                Authenticate(), RequirePassword()
            )
            w.delete("/settings/two-factor", disable).middleware(Authenticate(), RequirePassword())

        from karu.session import EncryptCookies, StartSession

        r.middleware(EncryptCookies(), StartSession()).group(_web)

    options = Options(
        routes=Routes(web=web_routes),
        users=users,
        migrations=_MIGRATIONS,
        listeners=[
            (TwoFactorChallenged, lambda e: events_seen.append(e)),
            (TwoFactorEnabled, lambda e: events_seen.append(e)),
            (TwoFactorDisabled, lambda e: events_seen.append(e)),
            (TwoFactorFailed, lambda e: events_seen.append(e)),
            (TwoFactorThrottled, lambda e: events_seen.append(e)),
            (RecoveryCodesGenerated, lambda e: events_seen.append(e)),
            (RecoveryCodeUsed, lambda e: events_seen.append(e)),
        ],
    )

    async with TestClient(options, env=_env()) as client:
        await client.app.migrator().run()
        hashed = await client.app.hasher.make("secret-pass")
        async with client.scope():
            u = await users.create(email="ada@example.com", password=hashed)

        # 1. Enable & confirm 2FA setup.
        with client.without_csrf(), client.acting_as(u), client.password_confirmed():
            setup_resp = await client.post("/settings/two-factor")
            setup_resp.assert_redirect("/settings/two-factor")
            code = setup_resp.two_factor_code(client.app)

            info = (await client.get("/settings/two-factor")).assert_ok().json()
            assert info["secret"]
            assert info["svg"].startswith("<svg ")

            # Invalid code rejected with 422.
            (
                await client.post("/settings/two-factor/confirm", json={"code": "000000"})
            ).assert_status(422)

            # Valid code confirms 2FA and returns 8 recovery codes.
            confirmed = (
                await client.post("/settings/two-factor/confirm", json={"code": code})
            ).assert_ok()
            codes = confirmed.json()["codes"]
            assert len(codes) == 8
            assert any(isinstance(e, TwoFactorEnabled) for e in events_seen)
            assert any(isinstance(e, RecoveryCodesGenerated) for e in events_seen)

            # Regenerate recovery codes replaces all 8.
            regen_resp = (await client.post("/settings/two-factor/recovery-codes")).assert_ok()
            new_codes = regen_resp.json()["codes"]
            assert len(new_codes) == 8
            assert set(new_codes) != set(codes)

        # Clear cookies to simulate a fresh browser logging in.
        client.clear_cookies()
        async with client.scope():
            refreshed = await users.find_by_id(u.id)
            assert refreshed is not None
            assert has_two_factor(refreshed)

        # 2. Login triggers 2FA challenge (JSON -> {two_factor: true}, not logged in).
        with client.without_csrf():
            login_resp = (
                await client.post(
                    "/login",
                    json={"email": "ada@example.com", "password": "secret-pass", "remember": True},
                )
            ).assert_ok()
            assert login_resp.json() == {"two_factor": True}
            (await client.get("/me")).assert_unauthorized()
            assert (await client.get("/two-factor-challenge")).json()["challenged"] == u.id
            assert any(isinstance(e, TwoFactorChallenged) for e in events_seen)

            # Complete challenge with a recovery code.
            rc = new_codes[0]
            (await client.post("/two-factor-challenge", json={"code": rc})).assert_ok()
            assert (await client.get("/me")).assert_ok().json()["user"] == u.id
            assert any(isinstance(e, RecoveryCodeUsed) and e.remaining == 7 for e in events_seen)

            # Re-login and test replay of used recovery code + rate limiting.
            client.clear_cookies()
            (
                await client.post(
                    "/login", json={"email": "ada@example.com", "password": "secret-pass"}
                )
            ).assert_ok()
            for _ in range(5):
                (await client.post("/two-factor-challenge", json={"code": rc})).assert_status(422)
            (await client.post("/two-factor-challenge", json={"code": rc})).assert_status(429)
            assert any(isinstance(e, TwoFactorFailed) for e in events_seen)
            assert any(isinstance(e, TwoFactorThrottled) for e in events_seen)

            # Challenge expires after 10 minutes.
            client.travel(timedelta(minutes=11))
            assert (await client.get("/two-factor-challenge")).json()["challenged"] is None

        # 3. Disable 2FA.
        with client.without_csrf(), client.acting_as(u), client.password_confirmed():
            (await client.delete("/settings/two-factor")).assert_ok()
            assert any(isinstance(e, TwoFactorDisabled) for e in events_seen)

        async with client.scope():
            after_disable = await users.find_by_id(u.id)
            assert after_disable is not None
            assert not has_two_factor(after_disable)


@pytest.mark.asyncio
async def test_verify_two_factor_stateless() -> None:
    users = ModelUsers(_TFUser)

    def api_routes(r: Router) -> None:
        async def token_exchange(req: Request) -> Response:
            data = await req.json()
            u = await users.find_by_email(str(data["email"]))
            updated = await verify_two_factor(req, u, str(data["code"]))
            return json_response({"ok": True, "user": updated.auth_id()})

        r.post("/token", token_exchange)

    options = Options(
        routes=Routes(api=api_routes, api_prefix="/api"), users=users, migrations=_MIGRATIONS
    )
    async with TestClient(options, env=_env()) as client:
        await client.app.migrator().run()
        hashed = await client.app.hasher.make("secret-pass")
        async with client.scope():
            creds = generate_two_factor_credentials()
            assert client.app.encrypter is not None
            u = await users.create(
                email="ada@example.com",
                password=hashed,
                two_factor_credentials_col=creds.encrypt(client.app.encrypter),
            )
            code = creds.current_code()

        # First call succeeds.
        (await client.post("/api/token", json={"email": u.email, "code": code})).assert_ok()
        # Immediate replay of the same TOTP code fails with 422.
        (await client.post("/api/token", json={"email": u.email, "code": code})).assert_status(422)


def test_qr_format_bits_iso_order() -> None:
    from karu.auth._qrcode import _format_bits, _write_format_and_version

    # ISO/IEC 18004: MSB (bit 14) at (8, 0) & (size-1, 8), LSB (bit 0) at (0, 8) & (8, size-1).
    grid = [[0] * 21 for _ in range(21)]
    _write_format_and_version(grid, 1, 0)
    fmt0 = _format_bits(0)
    assert fmt0 == 0x5412
    assert grid[8][0] == ((fmt0 >> 14) & 1) == 1
    assert grid[20][8] == ((fmt0 >> 14) & 1) == 1
    assert grid[0][8] == (fmt0 & 1) == 0
    assert grid[8][20] == (fmt0 & 1) == 0


@pytest.mark.asyncio
async def test_cross_user_session_clears_password_confirmation_and_setup() -> None:
    from karu.session import EncryptCookies, StartSession

    users = ModelUsers(_TFUser)

    def web_routes(r: Router) -> None:
        async def login(req: Request) -> Response:
            data = await req.json()
            found = await req.app.session_guard.attempt(
                req, str(data["email"]), str(data["password"])
            )
            return json_response({"ok": found is not None})

        async def do_confirm(req: Request) -> Response:
            data = await req.json()
            ok = await confirm_password(req, str(data["password"]))
            return json_response({"ok": ok})

        async def secret(req: Request) -> Response:
            return json_response({"ok": True})

        async def start_setup(req: Request) -> Response:
            await enable_two_factor(req)
            return json_response({"started": True})

        async def show_setup(req: Request) -> Response:
            setup = await pending_two_factor_setup(req)
            return json_response({"secret": setup.secret if setup else None})

        def _web(w: Router) -> None:
            w.post("/login", login)
            w.post("/confirm-password", do_confirm).middleware(Authenticate())
            w.get("/secret", secret).middleware(Authenticate(), RequirePassword())
            w.post("/setup", start_setup).middleware(Authenticate())
            w.get("/setup", show_setup).middleware(Authenticate())

        r.middleware(EncryptCookies(), StartSession()).group(_web)

    options = Options(routes=Routes(web=web_routes), users=users, migrations=_MIGRATIONS)
    async with TestClient(options, env=_env()) as client:
        await client.app.migrator().run()
        pw_a = await client.app.hasher.make("pass-a")
        pw_b = await client.app.hasher.make("pass-b")
        async with client.scope():
            await users.create(email="a@example.com", password=pw_a)
            await users.create(email="b@example.com", password=pw_b)

        with client.without_csrf():
            # User A logs in, confirms password, and starts pending 2FA setup.
            (
                await client.post("/login", json={"email": "a@example.com", "password": "pass-a"})
            ).assert_ok()
            (await client.post("/confirm-password", json={"password": "pass-a"})).assert_ok()
            (await client.get("/secret")).assert_ok()
            (await client.post("/setup")).assert_ok()
            assert (await client.get("/setup")).json()["secret"] is not None

            # User B logs into the same browser session without User A logging out.
            (
                await client.post("/login", json={"email": "b@example.com", "password": "pass-b"})
            ).assert_ok()
            # User B must NOT inherit User A's password confirmation or pending 2FA setup.
            (await client.get("/secret", headers={"accept": "application/json"})).assert_status(423)
            assert (await client.get("/setup")).json()["secret"] is None
