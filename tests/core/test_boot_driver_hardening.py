"""Systemic DX hardening regression tests (unmasked lazy attrs, boot parity, HttpFake, env)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console as RichConsole
from starlette.datastructures import Headers

from karu import App, Options
from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu._internal.scope import enter_unit, get_attr_without_masking
from karu.cache.commands import CacheClearCommand, CachePruneCommand
from karu.cache.database import DatabaseStore
from karu.cache.file_store import FileStore
from karu.cache.stores_extra import DiscardStore, FailoverStore
from karu.cache.stores_local import MemoryStore
from karu.config.env import Env, read_testing_env
from karu.config.models import from_env
from karu.console.command import ConsoleContext
from karu.crypt import generate_key
from karu.db import current as current_db
from karu.inertia import InertiaMiddleware
from karu.inertia import location as inertia_location
from karu.inertia import render as inertia_render
from karu.inertia import share as inertia_share
from karu.mail import Address, Message
from karu.mail.transports import (
    DiscardTransport,
    LogTransport,
    MemoryTransport,
    ResendTransport,
    SmtpTransport,
)
from karu.queue.contracts import JobEnvelope
from karu.queue.database import DatabaseDriver
from karu.queue.drivers_local import (
    DiscardDriver as QueueDiscardDriver,
)
from karu.queue.drivers_local import (
    MemoryDriver as QueueMemoryDriver,
)
from karu.queue.drivers_local import (
    SyncDriver,
)
from karu.queue.middleware import WithoutOverlapping
from karu.scaffold._api_template import API_TEMPLATE_FILES
from karu.scaffold._ssr_template import SSR_TEMPLATE_FILES
from karu.session._resolve import resolve_session_store
from karu.session.database import DatabaseSessionStore
from karu.session.stores import CookieSessionStore, FileSessionStore, MemorySessionStore
from karu.storage.local import LocalDisk
from karu.storage.memory import MemoryDisk
from karu.storage.s3 import S3Disk
from karu.testing import HttpFake
from karu.view import vendor_asset, view
from karu.view.commands import VendorPublishCommand
from karu.web.body import BoundedReceive
from karu.web.request import Request
from karu.web.response import Response

REPO_ROOT = Path(__file__).resolve().parents[2]


def _console_ctx(app: Any) -> ConsoleContext:
    buf = io.StringIO()
    return ConsoleContext(
        app=app,
        console=RichConsole(file=buf, force_terminal=False, no_color=True),
    )


def _dummy_request(app: Any) -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 50000),
    }

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(
        scope,
        BoundedReceive(_receive, max_bytes=1024 * 1024),
        headers=Headers(raw=[(b"host", b"localhost")]),
        ip="127.0.0.1",
        is_secure=False,
        host="localhost",
        app=app,
    )


class _ExplodingApp(App):
    """App subclass whose lazy properties raise AttributeError to verify zero masking."""

    def __init__(self) -> None:
        super().__init__(Options(env=read_testing_env({"APP_KEY": generate_key()})))

    @property
    def views(self) -> Any:
        raise AttributeError("inner boom in views")

    @property
    def vendor_assets(self) -> Any:
        raise AttributeError("inner boom in vendor_assets")

    @property
    def cache(self) -> Any:
        raise AttributeError("inner boom in cache")

    @property
    def db(self) -> Any:
        raise AttributeError("inner boom in db")

    @property
    def inertia(self) -> Any:
        raise AttributeError("inner boom in inertia")


def test_get_attr_without_masking_unit() -> None:
    class _Obj:
        present = 42

        @property
        def broken(self) -> int:
            raise AttributeError("missing inner dep")

    obj = _Obj()
    assert get_attr_without_masking(obj, "absent") is None
    assert get_attr_without_masking(obj, "absent", "fallback") == "fallback"
    assert get_attr_without_masking(obj, "present") == 42
    with pytest.raises(AttributeError, match="missing inner dep"):
        get_attr_without_masking(obj, "broken")


async def test_lazy_app_property_attribute_errors_propagate_unmasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _ExplodingApp()
    req = _dummy_request(app)
    ctx = _console_ctx(app)

    async with enter_unit(app, request=req):
        with pytest.raises(AttributeError, match="inner boom in views"):
            view("home")
        with pytest.raises(AttributeError, match="inner boom in vendor_assets"):
            vendor_asset("ui", "app.js")
        with pytest.raises(AttributeError, match="inner boom in views"):
            await VendorPublishCommand().handle(ctx)

        with pytest.raises(AttributeError, match="inner boom in cache"):
            await CacheClearCommand().handle(ctx)
        with pytest.raises(AttributeError, match="inner boom in cache"):
            await CachePruneCommand().handle(ctx)
        envelope = JobEnvelope(
            id="1",
            job_name="demo",
            payload={},
            queue="default",
        )

        async def _next_job() -> None:
            return None

        with pytest.raises(AttributeError, match="inner boom in cache"):
            await WithoutOverlapping(lambda _j, _e: "k").handle(None, envelope, _next_job)

        with pytest.raises(AttributeError, match="inner boom in db"):
            current_db()

        with pytest.raises(AttributeError, match="inner boom in inertia"):
            await inertia_render("Home", r=req)
        with pytest.raises(AttributeError, match="inner boom in inertia"):
            inertia_share("k", "v")
        with pytest.raises(AttributeError, match="inner boom in inertia"):
            inertia_location("/next", r=req)

        async def _next_http(_r: Request) -> Response:
            return Response(status=200, body=b"ok")

        with pytest.raises(AttributeError, match="inner boom in inertia"):
            await InertiaMiddleware().handle(req, _next_http)

    # Also verify a real App (not subclass) propagates AttributeError from lazy builders.
    real_app = App(Options(env=read_testing_env({"APP_KEY": generate_key()})))

    def _boom_cache(_app: Any) -> Any:
        raise AttributeError("builder boom cache")

    monkeypatch.setattr("karu._boot_runtime.build_cache", _boom_cache)
    with pytest.raises(AttributeError, match="builder boom cache"):
        await CacheClearCommand().handle(_console_ctx(real_app))


@pytest.mark.parametrize(
    ("driver", "expected_cls"),
    [
        ("memory", MemoryStore),
        ("database", DatabaseStore),
        ("file", FileStore),
        ("failover", FailoverStore),
        ("discard", DiscardStore),
    ],
)
async def test_all_builtin_cache_drivers_boot(
    tmp_path: Path, driver: str, expected_cls: type[Any]
) -> None:
    from karu.cache.database import create_cache_tables
    from karu.schema import Schema

    env = read_testing_env({"CACHE_DRIVER": driver}, root=tmp_path)
    async with App(Options(env=env)) as app:
        assert isinstance(app.cache.use().store, expected_cls)
        if driver == "database":
            await create_cache_tables(Schema(app.db))
        await app.cache.put("boot-key", {"ok": True}, ttl=60)
        expected = None if driver == "discard" else {"ok": True}
        assert await app.cache.get("boot-key") == expected


@pytest.mark.parametrize(
    ("driver", "expected_cls"),
    [
        ("cookie", CookieSessionStore),
        ("database", DatabaseSessionStore),
        ("memory", MemorySessionStore),
        ("file", FileSessionStore),
    ],
)
async def test_all_builtin_session_drivers_boot(
    tmp_path: Path, driver: str, expected_cls: type[Any]
) -> None:
    from karu.schema import Schema
    from karu.session.database import create_sessions_table
    from karu.session.session import generate_session_id

    env = read_testing_env({"APP_KEY": generate_key(), "SESSION_DRIVER": driver}, root=tmp_path)
    async with App(Options(env=env)) as app:
        store = resolve_session_store(_dummy_request(app), app.config.session, "karu_session")
        assert isinstance(store, expected_cls)
        sid = generate_session_id()
        if isinstance(store, CookieSessionStore):
            cookie = store.encode_cookie(sid, {"user": "ada"}, lifetime=60)
            decoded = store.decode_cookie(cookie.value)
            assert decoded is not None and decoded[0] == sid and decoded[1] == {"user": "ada"}
        else:
            if driver == "database":
                await create_sessions_table(Schema(app.db))
            await store.write(sid, {"user": "ada"}, lifetime=60)
            assert await store.read(sid) == {"user": "ada"}


@pytest.mark.parametrize(
    ("driver", "expected_cls"),
    [
        ("sync", SyncDriver),
        ("database", DatabaseDriver),
        ("discard", QueueDiscardDriver),
        ("memory", QueueMemoryDriver),
    ],
)
async def test_all_builtin_queue_drivers_boot(driver: str, expected_cls: type[Any]) -> None:
    from karu.queue.database import create_queue_tables
    from karu.schema import Schema

    env = read_testing_env({"QUEUE_DRIVER": driver})
    async with App(Options(env=env)) as app:
        drv = app.queue.use()
        assert isinstance(drv, expected_cls)
        if driver == "database":
            await create_queue_tables(Schema(app.db))
        if driver in ("database", "memory"):
            env_job = JobEnvelope(id="boot-1", job_name="boot.noop", payload={}, queue="default")
            await drv.push(env_job)
            assert await drv.size("default") == 1
        elif driver == "discard":
            env_job = JobEnvelope(id="boot-1", job_name="boot.noop", payload={}, queue="default")
            await drv.push(env_job)
            assert await drv.size("default") == 0
        else:
            assert await drv.size("default") == 0


@pytest.mark.parametrize(
    ("mailer", "expected_cls"),
    [
        ("log", LogTransport),
        ("discard", DiscardTransport),
        ("memory", MemoryTransport),
        ("smtp", SmtpTransport),
    ],
)
async def test_all_builtin_mailers_boot(mailer: str, expected_cls: type[Any]) -> None:
    env = read_testing_env({"MAIL_MAILER": mailer})
    async with App(Options(env=env)) as app:
        transport = app.mail.use()
        assert isinstance(transport, expected_cls)
        msg = Message(
            from_address=Address("noreply@example.test"),
            to=(Address("user@example.test"),),
            subject="Boot check",
            text="hello",
            headers={},
        )
        if isinstance(transport, SmtpTransport):
            assert transport.host == app.config.mail.host
            assert transport.port == app.config.mail.port
        else:
            await transport.send(msg)
            if isinstance(transport, MemoryTransport):
                assert len(transport.messages) == 1
                assert transport.messages[0].subject == "Boot check"


@pytest.mark.parametrize(
    ("disk", "expected_cls"),
    [
        ("local", LocalDisk),
        ("public", LocalDisk),
        ("memory", MemoryDisk),
    ],
)
async def test_all_builtin_filesystem_disks_boot(
    tmp_path: Path, disk: str, expected_cls: type[Any]
) -> None:
    env = read_testing_env({"FILESYSTEM_DISK": disk}, root=tmp_path)
    async with App(Options(env=env)) as app:
        d = app.storage.disk()
        assert isinstance(d, expected_cls)
        await d.put("boot/hello.txt", b"karu")
        assert await d.get("boot/hello.txt") == b"karu"


async def test_uppercase_builtin_disk_and_mailer_names_boot(tmp_path: Path) -> None:
    env = read_testing_env({"FILESYSTEM_DISK": "MEMORY", "MAIL_MAILER": "MEMORY"}, root=tmp_path)
    async with App(Options(env=env)) as app:
        disk = app.storage.disk()
        transport = app.mail.use()
        assert isinstance(disk, MemoryDisk)
        assert isinstance(transport, MemoryTransport)
        await disk.put("upper.txt", b"ok")
        assert await disk.get("upper.txt") == b"ok"
        await transport.send(
            Message(
                from_address=Address("a@example.test"),
                to=(Address("b@example.test"),),
                subject="Upper",
                text="ok",
                headers={},
            )
        )
        assert len(transport.messages) == 1


def test_invalid_drivers_fail_fast_while_custom_registrations_succeed() -> None:
    with pytest.raises(StartupError, match="Unsupported SESSION_DRIVER"):
        App(Options(env=read_testing_env({"SESSION_DRIVER": "bogus"})))

    with pytest.raises(StartupError, match="Unsupported MAIL_MAILER"):
        App(Options(env=read_testing_env({"MAIL_MAILER": "bogus"})))

    with pytest.raises(StartupError, match="Unsupported FILESYSTEM_DISK"):
        App(Options(env=read_testing_env({"FILESYSTEM_DISK": "bogus"})))

    custom_disk = MemoryDisk()
    custom_mailer = MemoryTransport()
    app = App(
        Options(
            env=read_testing_env(
                {
                    "FILESYSTEM_DISK": "custom_disk",
                    "MAIL_MAILER": "custom_mailer",
                    "SESSION_DRIVER": "custom_session",
                }
            ),
            disks={"custom_disk": custom_disk},
            mailers={"custom_mailer": custom_mailer},
            session_store=MemorySessionStore(),
        )
    )
    assert app.storage.disk() is custom_disk
    assert app.mail.use() is custom_mailer

    class _Pkg:
        def register(self, r: Any) -> None:
            r.disk("pkg_disk", MemoryDisk())
            r.mailer("pkg_mailer", MemoryTransport())

    pkg_app = App(
        Options(
            env=read_testing_env({"FILESYSTEM_DISK": "pkg_disk", "MAIL_MAILER": "pkg_mailer"}),
            packages=(_Pkg(),),
        )
    )
    assert isinstance(pkg_app.storage.disk(), MemoryDisk)
    assert isinstance(pkg_app.mail.use(), MemoryTransport)


@pytest.mark.parametrize(
    ("raw_val", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("true", True),
        ("false", False),
    ],
)
def test_s3_force_path_style_env_parsing_and_s3config_wiring(
    raw_val: str | None, expected: bool | None
) -> None:
    values: dict[str, str] = {"S3_BUCKET": "my-bucket"}
    if raw_val is not None:
        values["S3_FORCE_PATH_STYLE"] = raw_val
    env = read_testing_env(values)
    cfg = from_env(env)
    assert cfg.filesystems.s3_force_path_style is expected

    app = App(Options(env=env))
    disk = app.storage.disk("s3")
    assert isinstance(disk, S3Disk)
    assert disk.config.force_path_style is expected


def test_s3_force_path_style_invalid_bool_fails_boot() -> None:
    env = Env({"S3_FORCE_PATH_STYLE": "maybe"})
    with pytest.raises(StartupError, match="Invalid boolean for S3_FORCE_PATH_STYLE"):
        App(Options(env=env))


async def test_resend_transport_honors_ambient_http_fake() -> None:
    transport = ResendTransport(SecretStr("re_test_key"))
    msg = Message(
        from_address=Address("sender@example.com"),
        to=(Address("alice@example.com"),),
        subject="Hello",
        text="Hi",
    )
    with HttpFake() as fake:
        fake.fake("https://api.resend.com/emails", HttpFake.response(json={"id": "msg_1"}))
        await transport.send(msg)
        fake.assert_sent(
            lambda req, res: (
                str(req.url) == "https://api.resend.com/emails"
                and req.headers.get("authorization") == "Bearer re_test_key"
                and res.status == 200
            )
        )


async def test_http_fake_include_errors_preserves_status_and_transport_errors() -> None:
    with HttpFake() as fake:

        def _timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        fake.fake("https://slow.test/*", _timeout)
        async with httpx.AsyncClient(transport=fake.transport()) as client:
            with pytest.raises(httpx.ReadTimeout):
                await client.get("https://slow.test/hook")

        # Default include_errors=False skips None responses safely (GW-002).
        fake.assert_not_sent(lambda req, res: req.method == "GET" and res.ok)
        with pytest.raises(AssertionError):
            fake.assert_sent(lambda _req, res: res is None)

        # include_errors=True lets predicates inspect recorded TransportError entries (SYNC-006).
        fake.assert_sent(
            lambda req, res: str(req.url) == "https://slow.test/hook" and res is None,
            include_errors=True,
        )
        with pytest.raises(AssertionError):
            fake.assert_not_sent(
                lambda req, res: str(req.url) == "https://slow.test/hook" and res is None,
                include_errors=True,
            )


def test_scaffold_env_examples_synchronized() -> None:
    template_env = (
        REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template" / ".env.example"
    ).read_text(encoding="utf-8")
    starter_env = (REPO_ROOT / "starter" / ".env.example").read_text(encoding="utf-8")
    assert template_env == starter_env
    for token in (
        "# REDIS_URL=",
        "# SESSION_FILES_PATH=",
        "# MAIL_START_TLS=false",
        "# S3_FORCE_PATH_STYLE=",
    ):
        assert token in template_env
    assert "# S3_FORCE_PATH_STYLE=" in API_TEMPLATE_FILES[".env.example"]
    assert "# S3_FORCE_PATH_STYLE=" in SSR_TEMPLATE_FILES[".env.example"]
