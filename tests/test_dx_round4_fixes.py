"""Regression tests for all Round 4 DX, rendering, queue, storage, and testing fixes."""

from __future__ import annotations

import io
import sys
import warnings
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, cast

import pytest
import sqlalchemy as sa
from rich.console import Console as RichConsole
from starlette.datastructures import MutableHeaders

from karu import App, Options, Routes, model, process
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.auth.social import OAuthConfig, SocialUser
from karu.auth.social.oauth import OAuthProvider
from karu.cache.file_store import FileStore
from karu.cache.stores_extra import FailoverStore
from karu.cache.stores_local import MemoryStore
from karu.config import Env, HashingConfig
from karu.config.models import from_env as config_from_env
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.crypt import Encrypter, generate_key
from karu.db import open_db
from karu.docs import read_doc
from karu.factory import Factory
from karu.hash import Hasher
from karu.inertia.page import resolve_page_dict
from karu.mail import Address, Email, MailError, Message
from karu.middleware.cache_headers import if_none_match_hits
from karu.process import PendingProcess
from karu.queue import JobFailed, JobProcessed, JobProcessing, MemoryDriver, job
from karu.queue.batch_database import DatabaseBatchStore
from karu.queue.worker import execute_envelope
from karu.rate import Throttle
from karu.redis.stores import RedisCacheStore
from karu.routing import Router
from karu.scaffold import NewCommand, scaffold_app
from karu.schema import ColumnDef, Schema
from karu.session import Session
from karu.storage import (
    FileNotFoundOnDiskError,
    LocalDisk,
    S3Config,
    S3Disk,
    StorageError,
    StorageManager,
)
from karu.testing import CommandTester, TestClient
from karu.view import ViewEngine
from karu.web import Request, Response, file, json, public_asset_handler, text
from karu.web.send import send_file


def test_ledger001_decimal_zero_precision_and_scale() -> None:
    col_zero_scale = ColumnDef("qty", "decimal", precision=10, scale=0).compile_type("sqlite")
    assert isinstance(col_zero_scale, sa.Numeric)
    assert col_zero_scale.precision == 10
    assert col_zero_scale.scale == 0

    col_both_zero = ColumnDef("raw", "decimal", precision=0, scale=0).compile_type("sqlite")
    assert isinstance(col_both_zero, sa.Numeric)
    assert col_both_zero.precision == 0
    assert col_both_zero.scale == 0

    col_defaults = ColumnDef("price", "decimal").compile_type("sqlite")
    assert isinstance(col_defaults, sa.Numeric)
    assert col_defaults.precision == 10
    assert col_defaults.scale == 2


async def test_ledger002_factory_for_table_custom_and_no_pk() -> None:
    from karu.config import DatabaseConfig

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await schema.create(
            "currencies", lambda t: (t.string("code", 3).primary(), t.string("name"))
        )
        await schema.create("audit_log", lambda t: (t.string("event"),))

        cur_factory = Factory.for_table(
            "currencies", lambda _f: {"code": "EUR", "name": "Euro"}, pk="code"
        )
        created = await cur_factory.state({"name": "Euro Member"}).create(db=db)
        assert created == {"code": "EUR", "name": "Euro Member"}
        assert cur_factory.state({"name": "X"})._pk == "code"

        log_factory = Factory.for_table("audit_log", lambda _f: {"event": "boot"}, pk=None)
        row = await log_factory.create(db=db)
        assert row == {"event": "boot"}
        assert await db.table("audit_log").count() == 1
    finally:
        await db.close()


async def test_sso001_model_explicit_encrypter_outside_scope() -> None:
    from karu.config import DatabaseConfig

    @model.dataclass(table="secret_notes")
    class SecretNote(model.Model):
        body: Annotated[str, model.encrypted()]
        id: Annotated[int | None, model.pk()] = None

    enc = Encrypter(generate_key())
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await Schema(db).create("secret_notes", lambda t: (t.id(), t.text("body")))
        cipher = enc.encrypt_string("top-secret", domain="crypt")
        await db.table("secret_notes").insert({"body": cipher})

        items = await model.query(SecretNote, db=db, encrypter=enc).get()
        assert [item.body for item in items] == ["top-secret"]

        found = await model.find(SecretNote, 1, db=db, encrypter=enc)
        assert found is not None and found.body == "top-secret"

        found_req = await model.find_or_fail(SecretNote, 1, db=db, encrypter=enc)
        assert found_req.body == "top-secret"
    finally:
        await db.close()


async def test_batch001_queue_worker_unit_scope_lifecycle() -> None:
    from karu._internal.scope import current_unit, get_hidden_log_attrs

    seen: list[tuple[str, bool, Any]] = []

    @job(queue="default", tries=1)
    class FailingJob:
        hidden_log_attrs = ("secret_token",)

        def __init__(self, label: str = "x") -> None:
            self.label = label

        async def handle(self) -> None:
            seen.append(("handle", current_unit() is not None, get_hidden_log_attrs()))
            raise RuntimeError("boom")

    app = App(Options(jobs=[FailingJob], env=Env({"QUEUE_DRIVER": "memory"})))
    mgr = app.queue

    def on_processing(ev: JobProcessing) -> None:
        del ev
        seen.append(("processing", current_unit() is not None, get_hidden_log_attrs()))

    def on_failed(ev: JobFailed) -> None:
        del ev
        seen.append(("failed", current_unit() is not None, get_hidden_log_attrs()))

    def on_processed(ev: JobProcessed) -> None:
        del ev
        seen.append(("processed", current_unit() is not None, get_hidden_log_attrs()))

    app.events.listen(JobProcessing, on_processing)
    app.events.listen(JobFailed, on_failed)
    app.events.listen(JobProcessed, on_processed)

    env = await mgr.dispatch(FailingJob("a"))
    assert env is not None
    drv = mgr.use("memory")
    assert isinstance(drv, MemoryDriver)
    popped = await drv.pop(("default",))
    assert popped is not None
    receipt_id, dequeued = popped
    from dataclasses import replace

    dequeued = replace(dequeued, hidden_log_attrs=(("secret_token", "xyz"),))
    await execute_envelope(mgr, dequeued, driver=drv, receipt_id=receipt_id, rethrow=False)

    assert seen == [
        ("processing", True, ()),
        ("handle", True, (("secret_token", "xyz"),)),
        ("failed", True, ()),
        ("processed", True, ()),
    ]

    # Deserialize error path also runs inside UnitScope
    seen.clear()
    bad_env = type(dequeued)(
        id="bad-1",
        job_name="missing.job",
        payload={},
        queue="default",
        attempts=1,
        max_tries=1,
        backoff=(),
        timeout=5.0,
        available_at=0.0,
    )
    await execute_envelope(mgr, bad_env, driver=drv, receipt_id=None, rethrow=False)
    assert seen == [("failed", True, ()), ("processed", True, ())]


async def test_live002_send_file_etag_and_304(tmp_path: Path) -> None:
    asset = tmp_path / "css" / "app.css"
    asset.parent.mkdir(parents=True)
    asset.write_text("body { color: black; }", encoding="utf-8")

    assert if_none_match_hits('W/"abc"', '"abc"')

    def web_routes(r: Router) -> None:
        r.get(
            "/static/{path...}", public_asset_handler(tmp_path, cache_control="public, max-age=60")
        )

        async def custom_file(_req: Request) -> Response:
            return file(
                asset,
                media_type="text/css",
                headers={
                    "ETag": '"custom-v1"',
                    "Cache-Control": "public, max-age=120",
                    "Vary": "Accept-Encoding",
                    "Expires": "Wed, 21 Oct 2099 07:28:00 GMT",
                },
            )

        r.get("/custom.css", custom_file)

    async with TestClient(Options(routes=Routes(bare=web_routes))) as client:
        first = await client.get("/static/css/app.css")
        first.assert_ok()
        etag = first.headers["etag"]

        hit = await client.get("/static/css/app.css", headers={"If-None-Match": f"W/{etag}"})
        hit.assert_status(304)
        assert hit.content == b""
        assert hit.headers["etag"] == etag
        assert hit.headers["cache-control"] == "public, max-age=60"
        assert "last-modified" in hit.headers

        head_hit = await client.head("/static/css/app.css", headers={"If-None-Match": etag})
        head_hit.assert_status(304)
        assert head_hit.content == b""

        ranged = await client.get(
            "/static/css/app.css",
            headers={"If-None-Match": etag, "Range": "bytes=0-3"},
        )
        ranged.assert_status(304)

        ranged_miss = await client.get(
            "/static/css/app.css",
            headers={"If-None-Match": '"stale"', "Range": "bytes=0-3"},
        )
        ranged_miss.assert_status(206)
        assert ranged_miss.content == b"body"

        if_range_miss = await client.get(
            "/static/css/app.css",
            headers={"If-Range": '"stale"', "Range": "bytes=0-3"},
        )
        if_range_miss.assert_status(200)
        assert if_range_miss.content == b"body { color: black; }"

        custom_first = await client.get("/custom.css")
        custom_first.assert_ok()
        assert custom_first.headers["etag"] == '"custom-v1"'
        custom = await client.get(
            "/custom.css", headers={"If-None-Match": custom_first.headers["etag"]}
        )
        custom.assert_status(304)
        assert custom.headers["etag"] == '"custom-v1"'
        assert custom.headers["vary"] == "Accept-Encoding"
        assert custom.headers["expires"] == "Wed, 21 Oct 2099 07:28:00 GMT"

    # Direct send_file preserves cookies on 304
    sent: list[dict[str, Any]] = []

    async def capture_send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    async def dummy_recv() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    from karu.cookie import Cookie

    resp = file(asset, headers={"ETag": '"ck-1"'}).with_cookie(Cookie("a", "1"))
    status = await send_file(
        {"type": "http", "method": "GET", "headers": [(b"if-none-match", b'"ck-1"')]},
        dummy_recv,
        capture_send,
        resp,
    )
    assert status == 304
    hdrs = dict(sent[0]["headers"])
    assert hdrs[b"etag"] == b'"ck-1"'
    assert any(k == b"set-cookie" and b"a=1" in v for k, v in sent[0]["headers"])


def test_cli001_text_templates_and_email_text_view(tmp_path: Path) -> None:
    mail_dir = tmp_path / "mail"
    mail_dir.mkdir()
    (mail_dir / "welcome.txt").write_text("Hi {{ name }}!", encoding="utf-8")
    (mail_dir / "digest.txt.jinja").write_text("Digest: {{ label }}", encoding="utf-8")
    (mail_dir / "note.txt.jinja2").write_text("Note: {{ label }}", encoding="utf-8")
    (mail_dir / "welcome.html.jinja2").write_text("<p>{{ name }}</p>", encoding="utf-8")

    views = ViewEngine(tmp_path)
    assert views.render("mail.welcome.txt", {"name": "A & B <c>"}) == "Hi A & B <c>!"
    assert views.render("mail.digest", {"label": "1 < 2 & 3"}) == "Digest: 1 < 2 & 3"
    assert views.render("mail.note", {"label": "x > y & z"}) == "Note: x > y & z"
    assert views.render("mail.welcome", {"name": "A & B"}) == "<p>A &amp; B</p>"

    email_obj = (
        Email()
        .to("bob@example.com")
        .subject("Hello")
        .view("mail.welcome.html.jinja2", {"name": "A & B"})
        .text_view("mail.digest", {"label": "1 < 2 & 3"})
    )
    msg = email_obj.to_message(default_from=Address("noreply@example.com"), views=views)
    assert msg.html == "<p>A &amp; B</p>"
    assert msg.text == "Digest: 1 < 2 & 3"

    with pytest.raises(MailError, match="text view"):
        Email().to("bob@example.com").text_view("mail.digest").to_message(
            default_from=Address("noreply@example.com"), views=None
        )


def test_cli002_cli003_console_table_escapes_markup_and_cell_len() -> None:
    buf = io.StringIO()
    rich_con = RichConsole(file=buf, width=30, force_terminal=False, no_color=True, markup=True)
    ctx = ConsoleContext(console=rich_con)
    ctx.table(
        ["Col[A]", "Params"],
        [["漢字テスト日本語", "[signature,expires]"]],
        title="[bold]Title[/bold]",
        no_wrap_columns=("Params",),
    )
    out = buf.getvalue()
    assert "[bold]Title[/bold]" in out
    assert "Col[A]" in out
    assert "[signature,expires]" in out
    assert "漢字テスト日本語" in out

    for markup_enabled in (True, False):
        buf2 = io.StringIO()
        ctx2 = ConsoleContext(
            console=RichConsole(
                file=buf2, width=120, force_terminal=False, no_color=True, markup=markup_enabled
            )
        )
        ctx2.table(
            ["Header[x]"],
            [
                [
                    "[bold]literal[/bold]",
                ]
            ],
        )
        rendered = buf2.getvalue()
        assert "Header[x]" in rendered
        assert "[bold]literal[/bold]" in rendered
        buf3 = io.StringIO()
        ctx3 = ConsoleContext(
            console=RichConsole(
                file=buf3, width=120, force_terminal=False, no_color=True, markup=markup_enabled
            )
        )
        ctx3.table(["Path"], [["C:\\tmp\\"]])
        # Exactly one trailing backslash before the closing cell padding/border.
        assert "C:\\tmp\\ " in buf3.getvalue()
        assert "C:\\tmp\\\\" not in buf3.getvalue()


def test_cli008_inline_related_attachment_disposition() -> None:
    from karu.mail.message import Attachment

    msg = Message(
        from_address=Address("from@example.com"),
        to=(Address("to@example.com"),),
        subject="Logo",
        text="Hello",
        html='<img src="cid:logo">',
        attachments=(
            Attachment(
                filename="logo.png",
                content=b"\x89PNG",
                content_type="image/png",
                inline=True,
                content_id="logo",
            ),
        ),
    )
    mime_msg = msg.to_email_message()
    dispositions = [part.get_content_disposition() for part in mime_msg.walk()]
    assert "inline" in dispositions


async def test_live003_throttle_429_includes_ratelimit_headers() -> None:
    def routes(r: Router) -> None:
        async def ping(_req: Request) -> Response:
            return json({"ok": True})

        r.get("/ping", ping).middleware(Throttle(max_attempts=1, decay_seconds=60.0))

    async with TestClient(Options(routes=Routes(api=routes))) as client:
        ok = await client.get("/api/ping")
        ok.assert_ok()
        assert ok.headers["x-ratelimit-limit"] == "1"
        assert ok.headers["x-ratelimit-remaining"] == "0"

        blocked = await client.get("/api/ping")
        blocked.assert_status(429)
        assert "retry-after" in blocked.headers
        assert blocked.headers["x-ratelimit-limit"] == "1"
        assert blocked.headers["x-ratelimit-remaining"] == "0"


async def test_live005_ledger005_ssr_template_bare_static_and_post_home(tmp_path: Path) -> None:
    import subprocess

    target = scaffold_app("demo_ssr", dest_dir=tmp_path, ssr=True)
    prior_app = sys.modules.get("app")
    smoke_code = (
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        f"root = Path({str(target)!r})\n"
        "sys.path.insert(0, str(root))\n"
        "from karu.crypt import generate_key\n"
        "from karu.testing import TestClient\n"
        "import app.bootstrap as boot\n"
        "async def run():\n"
        "    async with TestClient(\n"
        "        boot.create_options(),\n"
        "        env={'APP_KEY': generate_key(), 'SESSION_SECURE_COOKIE': 'false'},\n"
        "    ) as client:\n"
        "        css = await client.get('/static/css/app.css')\n"
        "        css.assert_ok()\n"
        "        assert 'set-cookie' not in css.headers\n"
        "        home = await client.get('/', headers={'Accept': 'text/html'})\n"
        "        home.assert_ok()\n"
        "        assert 'set-cookie' in home.headers\n"
        '        marker = \'name="_token" value="\'\n'
        "        token = home.text.split(marker, 1)[1].split('\"', 1)[0]\n"
        "        forbidden = await client.post('/', headers={'Accept': 'text/html'})\n"
        "        forbidden.assert_status(419)\n"
        "        posted = await client.post(\n"
        "            '/', data={'_token': token}, headers={'Accept': 'text/html'}\n"
        "        )\n"
        "        posted.assert_redirect('/', status=303)\n"
        "asyncio.run(run())\n"
    )
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", smoke_code],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert sys.modules.get("app") is prior_app


async def test_live007_s3_wraps_obstore_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import obstore

    class FakeStore:
        def __init__(self, **_kw: Any) -> None:
            pass

    monkeypatch.setattr(obstore.store, "S3Store", FakeStore)

    async def boom_get(*_a: Any, **_kw: Any) -> Any:
        raise obstore.exceptions.GenericError("network down")

    async def missing_get(*_a: Any, **_kw: Any) -> Any:
        raise FileNotFoundError("no key")

    disk = S3Disk(S3Config(bucket="b", endpoint="http://127.0.0.1:9000", allow_http=True))

    monkeypatch.setattr(obstore, "get_async", boom_get)
    with pytest.raises(StorageError, match="network down"):
        await disk.get("file.txt")
    with pytest.raises(StorageError, match="network down"):
        await disk.stat("file.txt")

    async def boom_put(*_a: Any, **_kw: Any) -> Any:
        raise obstore.exceptions.PermissionDeniedError("denied")

    monkeypatch.setattr(obstore, "put_async", boom_put)
    with pytest.raises(StorageError, match="denied"):
        await disk.put("file.txt", b"hi")

    def boom_sign(*_a: Any, **_kw: Any) -> str:
        raise obstore.exceptions.GenericError("bad creds")

    monkeypatch.setattr(obstore, "sign", boom_sign)
    with pytest.raises(StorageError, match="bad creds"):
        disk.temporary_url("file.txt", timedelta(seconds=30))

    monkeypatch.setattr(obstore, "get_async", missing_get)
    with pytest.raises(FileNotFoundOnDiskError):
        await disk.get("missing.txt")


def test_cli004_command_tester_search_matches() -> None:
    tester = CommandTester()
    tester.answer_search("al", "alice", "zzz")
    assert (
        tester._next_search_answer("User", lambda q: [x for x in ("alice", "bob") if q in x])
        == "alice"
    )
    assert (
        tester._next_search_answer("User", lambda q: [x for x in ("alice", "bob") if q in x])
        == "alice"
    )
    with pytest.raises(AssertionError, match="matched no choices"):
        tester._next_search_answer("User", lambda q: [x for x in ("alice", "bob") if q in x])


def test_cli005_storage_manager_fake_inherits_default_encrypter_and_clock(tmp_path: Path) -> None:
    enc = Encrypter(generate_key())
    clock = FrozenClock()
    clock.freeze()
    mgr = StorageManager(
        default="local",
        disks={"local": LocalDisk(tmp_path, encrypter=enc, clock=clock)},
    )
    fake = mgr.fake("unregistered")
    signed = fake.temporary_url("doc.pdf", timedelta(minutes=5))
    assert "signature=" in signed.url
    assert signed.expires_at == clock.now() + timedelta(minutes=5)

    local_fake_1 = mgr.fake("local")
    local_fake_2 = mgr.fake("local")
    ephemeral_after_default_fake = mgr.fake("ephemeral")
    assert local_fake_1.temporary_url("a.pdf", timedelta(minutes=5)).expires_at == (
        clock.now() + timedelta(minutes=5)
    )
    assert local_fake_2.temporary_url("b.pdf", timedelta(minutes=5)).expires_at == (
        clock.now() + timedelta(minutes=5)
    )
    ephemeral_signed = ephemeral_after_default_fake.temporary_url("c.pdf", timedelta(minutes=5))
    assert "signature=" in ephemeral_signed.url
    assert ephemeral_signed.expires_at == clock.now() + timedelta(minutes=5)


async def test_batch002_process_quietly_suppresses_callbacks() -> None:
    out_cb: list[str] = []
    err_cb: list[str] = []
    res = await (
        process.quietly()
        .on_stdout(out_cb.append)
        .on_stderr(err_cb.append)
        .run([sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"])
    )
    assert res.stdout.strip() == "out"
    assert res.stderr.strip() == "err"
    assert out_cb == []
    assert err_cb == []

    noisy = await (
        PendingProcess().on_stdout(out_cb.append).run([sys.executable, "-c", "print('hello')"])
    )
    assert noisy.stdout.strip() == "hello"
    assert "".join(out_cb).strip() == "hello"


def test_batch004_failover_cache_with_and_without_redis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_local = App(
        Options(env=Env({"CACHE_DRIVER": "failover", "CACHE_PATH": str(tmp_path / "c1")}))
    )
    local_store = app_local.cache.use().store
    assert isinstance(local_store, FailoverStore)
    assert isinstance(local_store._primary, FileStore)
    assert isinstance(local_store._fallback, MemoryStore)

    app_redis = App(
        Options(
            env=Env(
                {
                    "CACHE_DRIVER": "failover",
                    "CACHE_PATH": str(tmp_path / "c2"),
                    "REDIS_URL": "redis://127.0.0.1:6379/0",
                }
            )
        )
    )
    redis_store = app_redis.cache.use().store
    assert isinstance(redis_store, FailoverStore)
    assert isinstance(redis_store._primary, RedisCacheStore)
    assert isinstance(redis_store._fallback, FileStore)

    # Fallback to MemoryStore when FileStore init raises OSError
    def fail_file(*_a: Any, **_kw: Any) -> Any:
        raise OSError("readonly")

    monkeypatch.setattr("karu.cache.file_store.FileStore", fail_file)
    app_ro = App(
        Options(
            env=Env(
                {
                    "CACHE_DRIVER": "failover",
                    "CACHE_PATH": str(tmp_path / "c3"),
                    "REDIS_URL": "redis://127.0.0.1:6379/0",
                }
            )
        )
    )
    ro_store = app_ro.cache.use().store
    assert isinstance(ro_store, FailoverStore)
    assert isinstance(ro_store._primary, RedisCacheStore)
    assert isinstance(ro_store._fallback, MemoryStore)


def test_batch006_queue_database_batches_autowired_even_when_preregistered() -> None:
    custom = MemoryDriver()
    app = App(
        Options(
            env=Env({"QUEUE_DRIVER": "database", "DB_URL": "sqlite+aiosqlite:///:memory:"}),
            queue_connections={"database": custom},
        )
    )
    assert isinstance(app.queue.batches, DatabaseBatchStore)
    assert app.queue.use("database") is custom


async def test_sso002_test_client_cookies_and_no_deprecation() -> None:
    def routes(r: Router) -> None:
        async def echo_cookies(req: Request) -> Response:
            return text(req.headers.get("cookie", ""))

        r.get("/cookies", echo_cookies)

    async with TestClient(Options(routes=Routes(bare=routes))) as client:
        client.set_cookie("session", "jar-val", path="/")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            res = await client.get("/cookies", cookies={"pref": "dark"})
        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert dep_warnings == []
        res.assert_ok()
        assert "session=jar-val" in res.text
        assert "pref=dark" in res.text
        assert "pref" not in client.cookies

        client.clear_cookies()
        assert client.cookies == {}


async def test_sso003_inertia_preserves_named_error_bags() -> None:
    sess = Session()
    sess.flash_errors({"email": ["Invalid email."]}, bag="login")
    sess.flash_errors({}, bag="empty_bag")

    @dataclass
    class FakeReq:
        headers: dict[str, str]
        session: Session
        path: str = "/login"
        query_string: str = ""

    from karu.inertia import Page

    payload = await resolve_page_dict(
        Page(component="Auth/Login"),
        cast(Request, FakeReq(headers={}, session=sess)),
        shared_props={},
        default_version="1",
    )
    assert payload["props"]["errors"] == {"login": {"email": ["Invalid email."]}}


def test_sso004_hashing_config_bcrypt_rounds_and_argon2_alias() -> None:
    cfg = config_from_env(Env({"HASH_DRIVER": "argon2", "HASH_BCRYPT_ROUNDS": "10"}))
    assert cfg.hashing.bcrypt_rounds == 10
    assert Hasher(cfg.hashing).driver == "argon2id"

    bh = Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=8))
    assert bh._bcrypt_rounds == 8
    assert (
        Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=8), bcrypt_rounds=5)._bcrypt_rounds == 5
    )


def test_sso005_options_social_providers_callable_factory() -> None:
    class DummyProvider(OAuthProvider):
        name = "dummy"
        authorize_url = "https://auth.example/authorize"
        token_url = "https://auth.example/token"
        userinfo_url = "https://auth.example/me"

        def _parse_user(self, raw: dict[str, Any], token_data: Any) -> SocialUser:
            del raw, token_data
            return SocialUser(id="1", email=None, name=None, avatar=None, access_token="t")

    app = App(
        Options(
            env=Env({"APP_NAME": "FactoryApp"}),
            social_providers=lambda cfg: {
                "dummy": DummyProvider(
                    OAuthConfig(
                        client_id=cfg.app.name,
                        client_secret=SecretStr("s"),
                        redirect_uri="https://app.example/cb",
                    )
                )
            },
        )
    )
    assert app.social.names() == ("dummy",)
    driver = app.social.driver("dummy")
    assert driver._config is not None
    assert driver._config.client_id == "FactoryApp"


async def test_scaffold_path_hint_and_cd_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="karu new <name> --dir=<parent>"):
        scaffold_app("sub/myapp")
    with pytest.raises(ValueError, match="karu new <name> --dir=<parent>"):
        scaffold_app(r"sub\myapp")

    buf = io.StringIO()
    con = Console(
        commands=[NewCommand()],
        console=RichConsole(file=buf, force_terminal=False, no_color=True, width=200),
    )
    code = await con.arun(["new", "demo_dir", f"--dir={tmp_path}", "--api"])
    assert code == 0, buf.getvalue()
    assert f"cd {tmp_path / 'demo_dir'}" in buf.getvalue()

    buf2 = io.StringIO()
    monkeypatch.chdir(tmp_path)
    con2 = Console(
        commands=[NewCommand()],
        console=RichConsole(file=buf2, force_terminal=False, no_color=True, width=200),
    )
    code2 = await con2.arun(["new", "demo_cwd", "--api"])
    assert code2 == 0, buf2.getvalue()
    assert "cd demo_cwd" in buf2.getvalue()


async def test_sso007_assert_redirect_matches_same_origin_absolute_url() -> None:
    def routes(r: Router) -> None:
        async def go_abs(_req: Request) -> Response:
            return Response(
                status=302, headers=MutableHeaders({"Location": "http://localhost/dashboard?tab=1"})
            )

        async def go_evil(_req: Request) -> Response:
            return Response(
                status=302, headers=MutableHeaders({"Location": "http://evil.example/dashboard"})
            )

        r.get("/abs", go_abs)
        r.get("/evil", go_evil)

    async with TestClient(Options(routes=Routes(bare=routes))) as client:
        (await client.get("/abs")).assert_redirect("/dashboard?tab=1")
        with pytest.raises(AssertionError):
            (await client.get("/evil")).assert_redirect("/dashboard")


def test_round4_docs_updated() -> None:
    doc_index = read_doc("documentation.md")
    assert "require explicit `Options(disks=..., mailers=...)`" not in doc_index

    db_doc = read_doc("database-and-migrations.md")
    assert "[--json]" in db_doc
    assert "Schema.alter" in db_doc
    assert "ColumnDef.change" in db_doc
    assert "Factory.for_table" in db_doc

    ops_doc = read_doc("async-and-operations.md")
    assert "TypeAliasType" in ops_doc
    assert "ListenerRegistration" in ops_doc
    assert "--api | --ssr" in ops_doc
    assert "QUEUE_DRIVER=database" in ops_doc
    assert "ConsoleContext" in ops_doc

    io_doc = read_doc("integrations-and-io.md")
    assert "S3_FORCE_PATH_STYLE" in io_doc
    assert "force_path_style=True" in io_doc
    assert "Email.text_view" in io_doc

    test_doc = read_doc("testing.md")
    assert "APP_KEY" in test_doc
    assert "set_cookie" in test_doc
    assert "clear_cookies" in test_doc

    sec_doc = read_doc("validation-and-security.md")
    assert "ViaGuard" in sec_doc
    assert "HASH_BCRYPT_ROUNDS" in sec_doc
    assert '"argon2"' in sec_doc
    assert "RedisCacheStore" in sec_doc
    assert "fail-closed" in sec_doc

    cfg_doc = read_doc("structure-and-config.md")
    assert "HASH_BCRYPT_ROUNDS" in cfg_doc
    assert "preserving any supplied driver" in ops_doc
    assert "requiring `karu[redis]`" in ops_doc
