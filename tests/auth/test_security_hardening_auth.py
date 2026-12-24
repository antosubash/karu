"""Regression tests for SEC-03, SEC-08, SEC-09, and SEC-16 (SocialUser)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from karu.auth import PasswordBroker, SessionGuard, create_password_reset_tokens_table
from karu.auth.social import GitHubProvider, OAuthConfig, SocialUser
from karu.auth.social.oauth import PENDING_LOGIN_SESSION_KEY
from karu.config import DatabaseConfig, HashingConfig
from karu.crypt import SecretStr
from karu.db import open_db
from karu.hash import Hasher
from karu.schema import Schema
from karu.session import DatabaseSessionStore, Session, create_sessions_table


@dataclass
class _MemUser:
    id: str
    email: str
    password: str
    _remember_token: str | None = None

    def auth_id(self) -> str:
        return self.id

    def auth_email(self) -> str:
        return self.email

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self._remember_token

    def set_remember_token(self, token: str | None) -> None:
        self._remember_token = token


class _MemUsers:
    def __init__(self, users: list[_MemUser]) -> None:
        self._users = {u.id: u for u in users}

    async def find_by_id(self, user_id: Any) -> _MemUser | None:
        return self._users.get(str(user_id))

    async def find_by_email(self, email: str) -> _MemUser | None:
        return next((u for u in self._users.values() if u.email == email), None)

    async def find_by_remember_token(self, user_id: Any, raw_token: str) -> _MemUser | None:
        u = self._users.get(str(user_id))
        if u is not None and u._remember_token is not None and u._remember_token == raw_token:
            return u
        return None

    async def update_password(self, user: _MemUser, hashed_password: str) -> None:
        user.password = hashed_password

    async def update_remember_token(self, user: _MemUser, raw_token: str | None) -> None:
        user.set_remember_token(raw_token)


# ---------------------------------------------------------------------------
# SEC-03: GitHubProvider requires verified=True on /user/emails
# ---------------------------------------------------------------------------


async def test_sec03_github_provider_rejects_unverified_primary_email() -> None:
    def handler(req: httpx2.Request) -> httpx2.Response:
        url = str(req.url)
        if "github.com/login/oauth/access_token" in url:
            return httpx2.Response(200, json={"access_token": "gh-secret-tok"})
        if "api.github.com/user/emails" in url:
            return httpx2.Response(
                200,
                json=[
                    {"email": "victim@example.com", "primary": True, "verified": False},
                    {"email": "secondary@example.com", "primary": False, "verified": True},
                ],
            )
        if "api.github.com/user" in url:
            return httpx2.Response(200, json={"id": 99, "login": "attacker"})
        return httpx2.Response(404)

    provider = GitHubProvider(transport=httpx2.MockTransport(handler))
    cfg = OAuthConfig("cid", SecretStr("csec"), "https://app.example.com/cb")
    sess = Session()
    sess.put(
        PENDING_LOGIN_SESSION_KEY,
        {
            "provider": "github",
            "client_id": "cid",
            "state": "st-1",
            "pkce_verifier": "ver-1",
            "expires_at": 9_999_999_999.0,
        },
    )
    req: Any = type(
        "_R", (), {"app": None, "session": sess, "query_params": {"state": "st-1", "code": "c"}}
    )()
    social_user = await provider.user_with(req, cfg)
    assert social_user.email is None
    assert social_user.email_verified is False


# ---------------------------------------------------------------------------
# SEC-08: PasswordBroker.reset() and SessionGuard.update_password() rotate remember_token
# ---------------------------------------------------------------------------


async def test_sec08_password_reset_and_update_rotate_remember_token(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")))
    hasher = Hasher(HashingConfig(time_cost=1, memory_cost=8192, parallelism=1))
    try:
        await create_password_reset_tokens_table(Schema(db))
        u = _MemUser(
            id="u-1",
            email="alice@example.com",
            password=await hasher.make("old-pass"),
            _remember_token="stolen-remember-1",
        )
        users = _MemUsers([u])
        sent: list[str] = []
        broker = PasswordBroker(
            db,
            users,
            hasher,
            on_send_reset=lambda _u, tok, _url: sent.append(tok),
        )
        assert await broker.send_reset_link("alice@example.com") is True
        assert await broker.reset("alice@example.com", sent[0], "new-pass-1") is True
        assert u.remember_token() is not None
        assert u.remember_token() != "stolen-remember-1"
        assert await users.find_by_remember_token("u-1", "stolen-remember-1") is None

        # SessionGuard.update_password() also rotates remember_token.
        after_reset_token = u.remember_token()
        assert after_reset_token is not None
        guard = SessionGuard(users, hasher=hasher)
        await guard.update_password(u, "new-pass-2")
        assert u.remember_token() is not None
        assert u.remember_token() != after_reset_token
        assert await users.find_by_remember_token("u-1", after_reset_token) is None
    finally:
        hasher.close()
        await db.close()


# ---------------------------------------------------------------------------
# SEC-09: DatabaseSessionStore supports UUID / string user_id
# ---------------------------------------------------------------------------


async def test_sec09_database_session_store_supports_uuid_user_id(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'sess.db'}")))
    try:
        await create_sessions_table(Schema(db))
        store = DatabaseSessionStore(db)
        uid_a = str(uuid.uuid4())
        uid_b = str(uuid.uuid4())
        sid_1 = "a" * 40
        sid_2 = "b" * 40
        sid_3 = "c" * 40

        await store.write(sid_1, {"k": 1}, 3600.0, user_id=uid_a)
        await store.write(sid_2, {"k": 2}, 3600.0, user_id=uid_a)
        await store.write(sid_3, {"k": 3}, 3600.0, user_id=uid_b)

        deleted = await store.invalidate_user_sessions(uid_a)
        assert deleted == 2
        assert await store.read(sid_1) is None
        assert await store.read(sid_2) is None
        assert await store.read(sid_3) == {"k": 3}
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# SEC-16 (SocialUser): repr() redacts access_token and refresh_token
# ---------------------------------------------------------------------------


def test_sec16_social_user_repr_redacts_tokens() -> None:
    u = SocialUser(
        id="42",
        email="a@example.com",
        email_verified=True,
        access_token="super-secret-access-token",
        refresh_token="super-secret-refresh-token",
    )
    rendered = repr(u)
    assert "super-secret-access-token" not in rendered
    assert "super-secret-refresh-token" not in rendered
    assert u.access_token == "super-secret-access-token"
    assert u.refresh_token == "super-secret-refresh-token"
