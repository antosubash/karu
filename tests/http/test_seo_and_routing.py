"""Regression tests for Karu v0.1.0 DX issues from karu-blog-seo (BLOG-001..BLOG-013)."""

from __future__ import annotations

import base64
import secrets
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, orm
from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu.auth import Authenticatable, ModelUsers
from karu.cache.file_store import FileStore
from karu.cache.stores_extra import FailoverStore
from karu.cli import main as karu_cli_main
from karu.config import DatabaseConfig, read_testing_env
from karu.config.env import Env
from karu.crypt.encrypter import Encrypter, generate_key
from karu.db import open_db
from karu.head import HeadConfig
from karu.middleware import MiddlewareStacks
from karu.migrate import Migration, Migrator
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.schema import Blueprint, Schema
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Request, Response
from karu.web.response import text

# ---------------------------------------------------------------------------
# BLOG-001: CACHE_DRIVER=file and CACHE_DRIVER=failover support + CacheConfig.path
# ---------------------------------------------------------------------------


async def test_cache_driver_file_and_cache_path(tmp_path: Path) -> None:
    env_default = read_testing_env({"CACHE_DRIVER": "file"}, root=tmp_path)
    app = App(Options(env=env_default))
    try:
        store = app.cache.use()._store
        assert isinstance(store, FileStore)
        await app.cache.put("k", {"v": 1}, ttl=60.0)
        assert await app.cache.get("k") == {"v": 1}
        assert (tmp_path / "storage" / "cache").is_dir()
        assert list((tmp_path / "storage" / "cache").glob("*.json"))
    finally:
        await app.close()

    app_rel = App(
        Options(
            env=read_testing_env({"CACHE_DRIVER": "file"}, root=tmp_path),
            configure=lambda cfg, _: replace(
                cfg, cache=replace(cfg.cache, path="custom/cache-dir")
            ),
        )
    )
    try:
        await app_rel.cache.put("rel", "ok", ttl=60.0)
        assert (tmp_path / "custom" / "cache-dir").is_dir()
        assert await app_rel.cache.get("rel") == "ok"
    finally:
        await app_rel.close()

    abs_dir = tmp_path / "abs_cache"
    app_abs = App(
        Options(
            env=read_testing_env({"CACHE_DRIVER": "file"}, root=tmp_path),
            configure=lambda cfg, _: replace(cfg, cache=replace(cfg.cache, path=str(abs_dir))),
        )
    )
    try:
        await app_abs.cache.put("abs", "yes", ttl=60.0)
        assert abs_dir.is_dir()
        assert await app_abs.cache.get("abs") == "yes"
    finally:
        await app_abs.close()


async def test_cache_driver_failover_and_invalid(tmp_path: Path) -> None:
    env = read_testing_env({"CACHE_DRIVER": "failover"}, root=tmp_path)
    app = App(Options(env=env))
    try:
        store = app.cache.use()._store
        assert isinstance(store, FailoverStore)
        assert isinstance(store._primary, FileStore)
        await app.cache.put("primary", "saved", ttl=60.0)
        assert await app.cache.get("primary") == "saved"

        async def _boom(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        store._primary.put_envelope = _boom  # type: ignore[method-assign]
        store._primary.get_envelope = _boom  # type: ignore[method-assign]
        await app.cache.put("fallback", "mem", ttl=60.0)
        assert await app.cache.get("fallback") == "mem"
    finally:
        await app.close()

    bad_env = Env({"CACHE_DRIVER": "memcached", "APP_KEY": generate_key()})
    with pytest.raises(StartupError, match="Unsupported CACHE_DRIVER"):
        App(Options(env=bad_env))


# ---------------------------------------------------------------------------
# BLOG-002: Authenticatable.remember_token() alias with a column of another name
# ---------------------------------------------------------------------------


class _Base(orm.Model, DeclarativeBase):
    pass


class _BlogUser(_Base):
    __tablename__ = "blog_users"

    email: Mapped[str]
    password_hash: Mapped[str]
    id: Mapped[int | None] = mapped_column(primary_key=True, default=None)
    remember_token_hash: Mapped[str | None] = mapped_column(
        "remember_token", info=orm.HIDDEN, default=None
    )

    def auth_id(self) -> int | str:
        return self.id if self.id is not None else 0

    def auth_password(self) -> str:
        return self.password_hash

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


def test_authenticatable_remember_token_alias() -> None:
    user = _BlogUser(email="a@example.com", password_hash="hashed", id=1)
    assert isinstance(user, Authenticatable)
    user.set_remember_token("tok-sha256")
    assert user.remember_token() == "tok-sha256"
    users = ModelUsers(_BlogUser)
    assert users._remember_token_field == "remember_token_hash"
    assert _BlogUser.__table__.c["remember_token"] is not None


# ---------------------------------------------------------------------------
# BLOG-003: migrate:fresh handles invalid SQLite FK target cleanly
# ---------------------------------------------------------------------------


async def test_sqlite_drop_all_tables_with_invalid_fk_target(tmp_path: Path) -> None:
    db_path = tmp_path / "broken_fk.db"
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_path}")))
    schema = Schema(db)
    try:

        def _users(bp: Blueprint) -> None:
            bp.id()
            bp.string("email")

        def _broken_posts(bp: Blueprint) -> None:
            bp.id()
            # Intentionally reversed arguments: references("id", "users")
            bp.foreign_id("author_id").references("id", "users")

        await schema.create("users", _users)
        await schema.create("posts", _broken_posts)
        assert set(await schema.tables()) == {"posts", "users"}

        await schema.drop_all_tables()
        assert await schema.tables() == []

        async def _up_users(s: Schema) -> None:
            await s.create("users", _users)

        async def _up_posts(s: Schema) -> None:
            def _valid_posts(bp: Blueprint) -> None:
                bp.id()
                bp.foreign_id("author_id").references("users", "id")

            await s.create("posts", _valid_posts)

        migrator = Migrator(
            db,
            [
                Migration(name="m001_users", up=_up_users),
                Migration(name="m002_posts", up=_up_posts),
            ],
        )
        await schema.create("broken", _broken_posts)
        await migrator.fresh()
        assert {"users", "posts"}.issubset(set(await schema.tables()))
        assert "broken" not in set(await schema.tables())
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# BLOG-005: `karu new --jinja` pure-Python Jinja2 Jinja scaffold
# ---------------------------------------------------------------------------


def test_scaffold_ssr_mode_and_cli_flag(tmp_path: Path) -> None:
    target = scaffold_app("blog_ssr", dest_dir=tmp_path, ssr=True)
    assert (target / "pyproject.toml").is_file()
    assert (target / "main.py").is_file()
    assert (target / ".env").is_file()
    assert (target / ".env.example").is_file()
    assert (target / "app" / "bootstrap.py").is_file()
    assert (target / "app" / "routes" / "web.py").is_file()
    assert (target / "public" / "css" / "app.css").is_file()
    assert (target / "resources" / "views" / "layouts" / "base.html").is_file()
    assert (target / "resources" / "views" / "pages" / "home.html").is_file()
    assert (target / "tests" / "feature" / "test_home.py").is_file()
    assert not (target / "package.json").exists()
    assert not (target / "vite.config.ts").exists()
    assert not (target / "tsconfig.json").exists()

    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "pnpm" not in readme

    # Verify the scaffolded SSR app boots and passes its generated smoke test.
    smoke_code = (
        "import asyncio, sys\n"
        "from dataclasses import replace\n"
        "from pathlib import Path\n"
        f"root = Path({str(target)!r})\n"
        "sys.path.insert(0, str(root))\n"
        "from karu.config import read_testing_env\n"
        "from karu.crypt import generate_key\n"
        "from karu.testing import TestClient\n"
        "from app.bootstrap import create_options\n"
        "async def run():\n"
        "    values = {'APP_KEY': generate_key()}\n"
        "    env = read_testing_env(values, root=root)\n"
        "    opts = replace(\n"
        "        create_options(),\n"
        "        env=env,\n"
        "        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name='My Blog')),\n"
        "    )\n"
        "    async with TestClient(opts) as client:\n"
        "        (await client.get('/up')).assert_ok()\n"
        "        home = await client.get('/', headers={'Accept': 'text/html'})\n"
        "        home.assert_ok()\n"
        "        home.assert_see('My Blog is up and running.')\n"
        "        home.assert_see('name=\"_token\"')\n"
        '        home.assert_dont_see(\'name="_token" value=""\')\n'
        "        css = await client.get('/static/css/app.css')\n"
        "        css.assert_ok()\n"
        "        assert 'text/css' in css.headers.get('content-type', '')\n"
        "asyncio.run(run())\n"
    )
    run_res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", smoke_code],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_res.returncode == 0, run_res.stderr or run_res.stdout

    runner = CliRunner()
    res = runner.invoke(karu_cli_main, ["new", "ssr_cli", f"--dir={tmp_path}", "--jinja"])
    assert res.exit_code == 0, res.output
    assert "pnpm" not in res.output
    assert (tmp_path / "ssr_cli" / "resources" / "views" / "pages" / "home.html").is_file()
    assert not (tmp_path / "ssr_cli" / "package.json").exists()

    with pytest.raises(ValueError, match="Cannot combine --api and --jinja"):
        scaffold_app("both_bad", dest_dir=tmp_path, api=True, ssr=True)

    conflict = runner.invoke(
        karu_cli_main, ["new", "both_cli", f"--dir={tmp_path}", "--api", "--jinja"]
    )
    assert conflict.exit_code != 0
    assert "Cannot combine --api and --jinja" in conflict.output


# ---------------------------------------------------------------------------
# BLOG-007: Options(head=...) accepts Callable[[Config], HeadConfig]
# ---------------------------------------------------------------------------


def test_options_head_factory_and_static() -> None:
    env = read_testing_env({"APP_URL": "https://blog.example"})
    app_fn = App(
        Options(
            env=env,
            configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="SEO Blog")),
            head=lambda cfg: HeadConfig(
                site_name=cfg.app.name,
                default_image=f"{cfg.app.url}/static/og.png",
            ),
        )
    )
    assert app_fn.head_config == HeadConfig(
        site_name="SEO Blog",
        default_image="https://blog.example/static/og.png",
    )

    static_cfg = HeadConfig(site_name="Static Site")
    app_static = App(Options(env=env, head=static_cfg))
    assert app_static.head_config == static_cfg


# ---------------------------------------------------------------------------
# BLOG-010: SessionConfig.files_path overrides FileSessionStore directory
# ---------------------------------------------------------------------------


async def test_session_files_path_override_keeps_cookie_path(tmp_path: Path) -> None:
    custom_rel = tmp_path / "custom" / "sessions"
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "SESSION_DRIVER": "file",
        },
        root=tmp_path,
    )

    def _mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession(), ValidateCSRFToken())

    async def _set(request: Request) -> Response:
        assert request.session is not None
        request.session.put("hello", "world")
        return text("ok")

    def _web(router: Router) -> None:
        router.get("/app/ping", _set)

    opts = Options(
        env=env,
        configure=lambda cfg, _: replace(
            cfg, session=replace(cfg.session, path="/app", files_path="custom/sessions")
        ),
        middleware=_mw,
        routes=Routes(web=_web),
    )
    async with TestClient(opts) as client:
        res = await client.get("/app/ping", headers={"Accept": "text/html"})
        res.assert_ok()
        assert custom_rel.is_dir()
        assert list(custom_rel.glob("*.json"))
        set_cookies = [v for k, v in res.headers.raw if k.lower() == b"set-cookie"]
        assert any(b"Path=/app" in sc for sc in set_cookies)


# ---------------------------------------------------------------------------
# BLOG-011: APP_KEY error message mentions required 'base64:' prefix
# ---------------------------------------------------------------------------


def test_app_key_error_hints_base64_prefix() -> None:
    raw_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    assert len(raw_b64) == 44
    with pytest.raises(ValueError, match=r"got 44.*prefix base64-encoded keys with 'base64:'"):
        Encrypter(raw_b64)

    short_prefixed = "base64:" + base64.b64encode(b"short").decode("ascii")
    with pytest.raises(ValueError) as exc_info:
        Encrypter(short_prefixed)
    assert "prefix base64-encoded keys" not in str(exc_info.value)


def test_head_title_does_not_duplicate_site_name() -> None:
    from karu.head import Head

    cfg = HeadConfig(site_name="blog")
    same = str(Head(cfg).title("blog").render())
    assert "<title>blog</title>" in same
    assert "blog — blog" not in same

    different = str(Head(cfg).title("About").render())
    assert "<title>About — blog</title>" in different
