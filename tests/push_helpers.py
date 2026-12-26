"""An app with push notifications and login, and browsers that can read what it sends."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import http_ece
import httpx2
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, orm
from karu.auth import Authenticate, ModelUsers, via
from karu.config import read_testing_env
from karu.notification import Notification, PushMessage, ShouldQueue, push_subscriptions_migration
from karu.pwa import PWA, push_subscriptions
from karu.routing import Router
from karu.schema import Schema
from karu.session import EncryptCookies, MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Request, Response, html, no_content

PASSWORD = "correct-horse"
PUSH_SERVICE = "https://push.example.net"


class _Base(orm.Model, DeclarativeBase):
    pass


class Member(_Base):
    __tablename__ = "members"

    id: Mapped[int] = mapped_column(primary_key=True, default=None)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    remember_token_hash: Mapped[str | None] = mapped_column(default=None, info=orm.HIDDEN)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


class Browser:
    """One browser's subscription, with the private key that reads its messages."""

    def __init__(self, name: str) -> None:
        self.endpoint = f"{PUSH_SERVICE}/send/{name}-secret"
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.auth = name.encode().ljust(16, b".")[:16]

    @property
    def data(self) -> dict[str, Any]:
        """What ``PushSubscription.toJSON()`` returns."""
        point = self.private.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        keys = {"p256dh": base64url(point), "auth": base64url(self.auth)}
        return {"endpoint": self.endpoint, "expirationTime": None, "keys": keys}

    def read(self, request: httpx2.Request) -> dict[str, Any]:
        text = http_ece.decrypt(
            request.content, private_key=self.private, auth_secret=self.auth, version="aes128gcm"
        )
        return json.loads(text)


def base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


class Shipped(Notification):
    def via(self, notifiable: Any) -> tuple[str, ...]:
        return ("push",)

    def to_push(self, notifiable: Any) -> PushMessage:
        return PushMessage("Order shipped", body="It is on its way", url="/orders/1")


class QueuedShipped(Shipped, ShouldQueue):
    queue = "alerts"
    tries = 2
    backoff = (3.0, 9.0)


async def _start(_request: Request) -> Response:
    return no_content()


async def _log_in(request: Request) -> Response:
    form = await request.all_input()
    await request.app.session_guard.attempt(
        request, form["email"], PASSWORD, remember=bool(form.get("remember"))
    )
    return no_content()


async def _log_out(request: Request) -> Response:
    await request.app.session_guard.logout(request)
    return no_content()


async def _change_password(request: Request) -> Response:
    guard = request.app.session_guard
    member = await guard.authenticate_request(request)
    await guard.change_password(member, PASSWORD, "another-horse")
    return no_content()


async def _by_token(request: Request) -> Any:
    """Sign Ann in without a session."""
    return await request.app.users.find_by_id(1) if request.bearer_token() == "ann" else None


async def _home(request: Request) -> Response:
    pwa = request.app.pwa
    assert pwa is not None
    return html(
        f"<!doctype html><title>Shop</title>{pwa.head()}<h1>Shop</h1>"
        "<button data-pwa-push hidden>Notifications</button>"
    )


def _web(router: Router) -> None:
    session = (EncryptCookies(), StartSession(MemorySessionStore()), ValidateCSRFToken())
    router.middleware(*session).group(_pages)


def _pages(router: Router) -> None:
    router.get("/login", _start)
    router.get("/", _home)
    router.get("/orders/{id}", _home)
    router.post("/login", _log_in)
    router.post("/logout", _log_out)
    router.post("/password", _change_password)
    router.middleware(via(_by_token)).group(
        lambda tokens: tokens.post("/token/push-subscriptions", push_subscriptions.store)
    )
    router.middleware(Authenticate()).group(
        lambda members: members.singleton(
            "push-subscriptions", push_subscriptions, only=("store", "destroy")
        )
    )


def push_options(env: dict[str, str] | None = None, **options: Any) -> Options:
    options.setdefault("pwa", PWA(push="/push-subscriptions"))
    return Options(
        env=read_testing_env(
            {"APP_URL": "https://shop.test", "SESSION_SECURE_COOKIE": "false", **(env or {})}
        ),
        routes=Routes(web=_web),
        users=ModelUsers(Member, remember_token_col="remember_token_hash"),
        migrations=(push_subscriptions_migration(),),
        **options,
    )


class Site:
    """A running app with two members."""

    def __init__(self, client: TestClient, ann: Member, bob: Member) -> None:
        self.client, self.app, self.ann, self.bob = client, client.app, ann, bob

    async def rows(self) -> list[dict[str, Any]]:
        return await self.app.db.table("push_subscriptions").order_by("id").get()


@asynccontextmanager
async def push_site(
    url: str, env: dict[str, str] | None = None, **options: Any
) -> AsyncGenerator[Site]:
    app = App(push_options({"DB_URL": url, **(env or {})}, **options))
    async with TestClient(app) as client, app.scope():
        await add_members(app)
        members: Sequence[Any] = [await app.users.find_by_id(number) for number in (1, 2)]
        yield Site(client, *members)


async def add_members(app: App) -> None:
    """Make the tables, and Ann and Bob in them."""
    await app.migrator().run()
    schema = Schema(app.db)
    if not await schema.has_table("members"):

        def columns(t: Any) -> None:
            t.id()
            t.string("email").unique()
            t.string("password")
            t.string("remember_token_hash").nullable()

        await schema.create("members", columns)
        hashed = await app.hasher.make(PASSWORD)
        async with app.db.session() as session:
            session.add_all(
                [Member(email=f"{name}@shop.test", password=hashed) for name in ("ann", "bob")]
            )
