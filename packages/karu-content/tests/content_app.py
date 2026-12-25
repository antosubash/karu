"""Shared minimal Karu app fixture for ``karu-content`` tests."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from karu import Options, db, orm
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_content import Collection, ContentPackage, Field, anyone

_CSRF_RE = re.compile(r'name="_token"\s+value="([^"]+)"')


class AppBase(orm.Model, DeclarativeBase):
    """Test app model base."""


class User(orm.Timestamps, AppBase):
    """Minimal authenticatable user model for tests."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    remember_token_hash: Mapped[str | None] = mapped_column(default=None, info=orm.HIDDEN)
    is_staff: Mapped[bool] = mapped_column(default=True)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


async def _create_users(schema: Schema) -> None:
    def define(t: Blueprint) -> None:
        t.id()
        t.string("name", 120)
        t.string("email", 255).unique()
        t.string("password", 255)
        t.string("remember_token_hash", 255).nullable()
        t.boolean("is_staff").default(True)
        t.timestamps_tz()

    await schema.create("users", define)


USER_MIGRATION = Migration(name="0001_create_users", up=_create_users)


def sample_collections() -> tuple[Collection, ...]:
    return (
        Collection(slug="articles", label="Articles", singular="Article", path="/articles"),
        Collection(slug="news", label="News", singular="News item", path="/news"),
        Collection(
            slug="assets",
            label="Assets",
            singular="Asset",
            path="/assets",
            fields=(
                Field("download_url", "Download URL", kind="url", required=True),
                Field("file_size", "File Size", kind="text"),
                Field(
                    "license",
                    "License",
                    kind="select",
                    options=(("mit", "MIT"), ("cc-by", "CC-BY")),
                ),
            ),
        ),
    )


def app_options(
    pkg: ContentPackage | None = None,
    *,
    content_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> Options:
    env = read_testing_env(
        {
            "APP_NAME": "Karu Test",
            "APP_URL": "http://testserver",
            "MAIL_MAILER": "memory",
            "QUEUE_CONNECTION": "sync",
            **(extra_env or {}),
        }
    )
    package = pkg or ContentPackage(
        can_edit=anyone,
        collections=sample_collections(),
        content_dir=content_dir,
        subscribe_throttle=None,
    )
    return Options(
        env=env,
        users=ModelUsers(User),
        migrations=(USER_MIGRATION,),
        packages=(package,),
    )


class Browser(TestClient):
    """TestClient subclass sending browser-like Accept headers."""

    async def request(self, method: str, url: str, **kwargs: Any) -> Any:
        incoming = dict(kwargs.pop("headers", None) or {})
        if not any(k.lower() == "accept" for k in incoming):
            incoming["accept"] = "text/html"
        return await super().request(method, url, headers=incoming, **kwargs)


async def create_user(
    client: TestClient,
    *,
    email: str = "editor@example.com",
    password: str = "secret-pass-123",
    name: str = "Ada Editor",
    is_staff: bool = True,
) -> User:
    hashed = await client.app.hasher.make(password)
    async with client.app.scope(), db.session() as session:
        u = User(name=name, email=email, password=hashed, is_staff=is_staff)
        session.add(u)
        await session.flush()
        await session.refresh(u)
        return u


def csrf_from(html: str) -> str:
    match = _CSRF_RE.search(html)
    assert match is not None, "CSRF token not found in HTML response"
    return match.group(1)


async def sign_in(
    client: TestClient,
    *,
    email: str = "editor@example.com",
    password: str = "secret-pass-123",
    editor_path: str = "/content-studio",
) -> str:
    page = await client.get(f"{editor_path}/login")
    page.assert_ok()
    token = csrf_from(page.text)
    resp = await client.post(
        f"{editor_path}/login",
        data={"_token": token, "email": email, "password": password},
    )
    resp.assert_redirect(editor_path)
    studio = await client.get(editor_path)
    studio.assert_ok()
    return csrf_from(studio.text)


async def create_entry_via_studio(
    client: TestClient,
    token: str,
    *,
    collection_slug: str = "articles",
    title: str = "Hello Karu",
    slug: str = "",
    summary: str = "Short summary",
    body_markdown: str = "## Intro\n\nHello **world**.",
    body_format: str = "markdown",
    tags: str = "python, karu",
    publish: bool = True,
    extra: dict[str, Any] | None = None,
) -> int:
    data: dict[str, Any] = {
        "_token": token,
        "collection_slug": collection_slug,
        "title": title,
        "slug": slug,
        "summary": summary,
        "body_format": body_format,
        "body_markdown": body_markdown,
        "tags": tags,
        "action": "publish" if publish else "save",
        **(extra or {}),
    }
    resp = await client.post("/content-studio/entries", data=data)
    assert resp.status_code == 303
    location = resp.headers["location"]
    match = re.search(r"/entries/(\d+)/(?:edit|blocks)", location)
    assert match is not None, f"Unexpected redirect location: {location}"
    return int(match.group(1))
