"""Regression tests for Stage A delta review fixes on Round 4 changes."""

from __future__ import annotations

import io
import os
import shlex
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, cast

import httpx
import pytest
from redis.exceptions import RedisError
from rich.console import Console as RichConsole
from starlette.datastructures import MutableHeaders

from karu import App, Options, Routes, model
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu._internal.scope import current_unit
from karu.cache.stores_extra import FailoverStore
from karu.cache.stores_local import MemoryStore
from karu.config import DatabaseConfig, Env, HashingConfig
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.crypt import Encrypter, generate_key
from karu.db import open_db
from karu.factory import Factory
from karu.hash import Hasher
from karu.inertia import Page
from karu.inertia.page import resolve_page_dict
from karu.queue import JobReleasedError, MemoryDriver, job
from karu.queue.worker import execute_envelope
from karu.routing import Router
from karu.scaffold import NewCommand
from karu.schema import Schema
from karu.session import Session
from karu.storage import S3Config, S3Disk, StorageError
from karu.testing import CommandTester, TestClient
from karu.testing.web import TestResponse
from karu.view import ViewEngine, ViewNotFoundError
from karu.web import Request, Response, file, text
from karu.web.send import send_file


def test_view_html_first_lookup_and_reject_text_html_response(tmp_path: Path) -> None:
    for ext in (".txt.jinja2", ".txt.jinja", ".txt"):
        sub = tmp_path / ext.lstrip(".").replace(".", "_")
        sub.mkdir()
        (sub / "welcome.html").write_text("<p>{{ name }}</p>", encoding="utf-8")
        (sub / f"welcome{ext}").write_text("TXT {{ name }}", encoding="utf-8")
        (sub / f"only{ext}").write_text("RAW {{ name }}", encoding="utf-8")
        views = ViewEngine(sub)
        assert (
            views.view("welcome", {"name": "<b>&</b>"}).body == b"<p>&lt;b&gt;&amp;&lt;/b&gt;</p>"
        )
        assert views.render("only", {"name": "<b>&</b>"}) == "RAW <b>&</b>"
        with pytest.raises(ViewNotFoundError, match="Plain-text template"):
            views.view("only", {"name": "x"})
        with pytest.raises(ViewNotFoundError, match="Plain-text template"):
            views.view(f"only{ext}", {"name": "x"})


async def test_send_file_atomic_single_open_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karu.web import send as send_mod

    asset = tmp_path / "data.txt"
    asset.write_text("v1", encoding="utf-8")
    real_open = send_mod.open_regular_file

    def open_then_replace(path: os.PathLike[str] | str) -> Any:
        opened = real_open(path)
        replacement = tmp_path / "data.txt.new"
        replacement.write_text("version-two-much-longer", encoding="utf-8")
        replacement.replace(path)
        return opened

    monkeypatch.setattr(send_mod, "open_regular_file", open_then_replace)
    sent: list[dict[str, Any]] = []

    async def capture_send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    async def dummy_recv() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    status = await send_file(
        {"type": "http", "method": "GET", "headers": []},
        dummy_recv,
        capture_send,
        file(asset, media_type="text/plain"),
    )
    assert status == 200
    hdrs = dict(sent[0]["headers"])
    body = b"".join(m["body"] for m in sent[1:])
    assert body == b"v1"
    assert hdrs[b"content-length"] == b"2"


async def test_failover_redis_locks_fail_closed_and_clock_shared(tmp_path: Path) -> None:
    class DownRedisStore(MemoryStore):
        async def get_envelope(self, key: str) -> Any:
            raise RedisError("redis down")

        async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
            raise RedisError("redis down")

    fallback = MemoryStore()
    fo = FailoverStore(DownRedisStore(), fallback, failover_locks=False)
    assert await fo.get("missing", "d") == "d"
    with pytest.raises(RedisError, match="redis down"):
        await fo.acquire_lock("job-lock", "w1", 10.0)

    frozen = FrozenClock(datetime(2026, 6, 1, tzinfo=UTC))
    app = App(
        Options(
            env=Env(
                {
                    "CACHE_DRIVER": "failover",
                    "CACHE_PATH": str(tmp_path / "cache"),
                    "REDIS_URL": "redis://127.0.0.1:6379/0",
                }
            )
        )
    )
    app.set_clock(frozen)
    store = app.cache.use().store
    assert isinstance(store, FailoverStore)
    assert store._failover_locks is False
    assert store._primary._clock.now() == frozen.now()
    frozen.travel(timedelta(minutes=5))
    assert store._primary._clock.now() == frozen.now()
    assert store._fallback._clock.now() == frozen.now()


async def test_queue_worker_drains_finishers_before_chain_retry_and_fail() -> None:
    events: list[str] = []

    @job(queue="default", tries=1)
    class JobA:
        def __init__(self, mode: str = "ok") -> None:
            self.mode = mode

        async def handle(self) -> None:
            unit = current_unit()
            assert unit is not None and unit.finisher is not None
            unit.finisher.register(
                lambda: events.append(f"finish:{self.mode}"),
                __import__("contextvars").copy_context(),
            )
            events.append(f"handle:{self.mode}")
            if self.mode == "release":
                raise JobReleasedError(delay=1.0)
            if self.mode == "fail":
                raise RuntimeError("boom")

    @job(queue="default", tries=1)
    class JobB:
        async def handle(self) -> None:
            events.append("handle:B")

    app_sync = App(Options(jobs=[JobA, JobB], env=Env({"QUEUE_DRIVER": "sync"})))
    await app_sync.queue.chain([JobA("ok"), JobB()]).dispatch()
    assert events == ["handle:ok", "finish:ok", "handle:B"]

    events.clear()
    app_mem = App(Options(jobs=[JobA, JobB], env=Env({"QUEUE_DRIVER": "memory"})))
    drv = app_mem.queue.use("memory")
    assert isinstance(drv, MemoryDriver)
    await app_mem.queue.dispatch(JobA("release"))
    receipt_rel, env_rel = cast(tuple[str, Any], await drv.pop(("default",)))
    await execute_envelope(app_mem.queue, env_rel, driver=drv, receipt_id=receipt_rel)
    assert events == ["handle:release", "finish:release"]

    events.clear()
    await app_mem.queue.dispatch(JobA("fail"))
    receipt_fail, env_fail = cast(tuple[str, Any], await drv.pop(("default",)))
    await execute_envelope(app_mem.queue, env_fail, driver=drv, receipt_id=receipt_fail)
    assert events == ["handle:fail", "finish:fail"]


async def test_factory_custom_pk_relationships_keyless_rejection_and_writer_reload() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await schema.create(
            "currencies", lambda t: (t.string("code", 3).primary(), t.string("name"))
        )
        await schema.create(
            "prices", lambda t: (t.id(), t.string("currency_code", 3), t.integer("amount"))
        )
        await schema.create("logs", lambda t: (t.string("msg"),))

        cur_f = Factory.for_table(
            "currencies", lambda _f: {"code": "EUR", "name": "Euro"}, pk="code"
        )
        price_f = Factory.for_table("prices", lambda _f: {"amount": 100})
        log_f = Factory.for_table("logs", lambda _f: {"msg": "hi"}, pk=None)

        parent = await cur_f.has(price_f, count=2, foreign_key="currency_code").create(db=db)
        assert parent["code"] == "EUR"
        rows = await db.table("prices").where("currency_code", "EUR").get()
        assert len(rows) == 2

        child = await price_f.for_parent(
            Factory.for_table(
                "currencies", lambda _f: {"code": "USD", "name": "Dollar"}, pk="code"
            ),
            foreign_key="currency_code",
        ).create(db=db)
        assert child["currency_code"] == "USD"

        with pytest.raises(ValueError, match="keyless factory"):
            await log_f.has(price_f, foreign_key="currency_code").create(db=db)
        with pytest.raises(ValueError, match="keyless factory"):
            await price_f.for_parent(log_f, foreign_key="currency_code").create(db=db)
    finally:
        await db.close()

    # Confirm post-insert reload calls use_writer()
    used_writer: list[bool] = []

    class _QuerySpy:
        def __init__(self) -> None:
            self._writer = False

        async def insert(self, _attrs: Any, returning: Any = None) -> Any:
            del returning
            return type("R", (), {"rows": [{"code": "GBP"}], "lastrowid": None})()

        def use_writer(self) -> _QuerySpy:
            self._writer = True
            used_writer.append(True)
            return self

        def where(self, _col: str, _val: Any) -> _QuerySpy:
            return self

        async def first(self) -> dict[str, Any]:
            assert self._writer is True
            return {"code": "GBP", "name": "Pound", "default_col": "db-default"}

    class _DbSpy:
        def table(self, _name: str) -> _QuerySpy:
            return _QuerySpy()

    reloaded = await Factory.for_table(
        "currencies", lambda _f: {"code": "GBP", "name": "Pound"}, pk="code"
    ).create(db=_DbSpy())
    assert used_writer == [True]
    assert reloaded["default_col"] == "db-default"


@model.dataclass(table="enc_notes")
class _EncNote(model.Model):
    body: Annotated[str, model.encrypted()]
    author_id: int
    id: Annotated[int | None, model.pk()] = None
    author: Annotated[_EncAuthor | None, model.BelongsTo(foreign_key="author_id")] = None


@model.dataclass(table="enc_tags")
class _EncTag(model.Model):
    secret_label: Annotated[str, model.encrypted()]
    id: Annotated[int | None, model.pk()] = None


@model.dataclass(table="enc_author_tag")
class _EncAuthorTagPivot(model.Model):
    author_id: int
    tag_id: int
    note: Annotated[str, model.encrypted()]
    id: Annotated[int | None, model.pk()] = None


@model.dataclass(table="enc_authors")
class _EncAuthor(model.Model):
    name: str
    secret_bio: Annotated[str, model.encrypted()]
    id: Annotated[int | None, model.pk()] = None
    notes: Annotated[
        list[_EncNote] | None, model.HasMany(target=_EncNote, foreign_key="author_id")
    ] = None
    tags: Annotated[
        list[_EncTag] | None,
        model.BelongsToMany(
            target=_EncTag,
            table="enc_author_tag",
            foreign_pivot_key="author_id",
            related_pivot_key="tag_id",
            pivot_model=_EncAuthorTagPivot,
        ),
    ] = None


async def test_model_explicit_encrypter_propagates_to_eager_and_pivot_relations() -> None:
    enc = Encrypter(generate_key())
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await schema.create(
            "enc_authors", lambda t: (t.id(), t.string("name"), t.text("secret_bio"))
        )
        await schema.create("enc_notes", lambda t: (t.id(), t.integer("author_id"), t.text("body")))
        await schema.create("enc_tags", lambda t: (t.id(), t.text("secret_label")))
        await schema.create(
            "enc_author_tag",
            lambda t: (t.id(), t.integer("author_id"), t.integer("tag_id"), t.text("note")),
        )
        await db.table("enc_authors").insert(
            {
                "id": 1,
                "name": "Ada",
                "secret_bio": enc.encrypt_string("bio-secret", domain="crypt"),
            }
        )
        await db.table("enc_notes").insert(
            {"author_id": 1, "body": enc.encrypt_string("note-secret", domain="crypt")}
        )
        await db.table("enc_tags").insert(
            {"id": 7, "secret_label": enc.encrypt_string("tag-secret", domain="crypt")}
        )
        await db.table("enc_author_tag").insert(
            {
                "author_id": 1,
                "tag_id": 7,
                "note": enc.encrypt_string("pivot-secret", domain="crypt"),
            }
        )

        authors = (
            await model.query(_EncAuthor, db=db, encrypter=enc).with_("notes.author", "tags").get()
        )
        assert len(authors) == 1
        assert authors[0].secret_bio == "bio-secret"
        assert authors[0].notes is not None
        assert authors[0].tags is not None
        assert [n.body for n in authors[0].notes] == ["note-secret"]
        assert authors[0].notes[0].author is not None
        assert authors[0].notes[0].author.secret_bio == "bio-secret"
        assert [t.secret_label for t in authors[0].tags] == ["tag-secret"]
        assert authors[0].tags[0]._karu_pivot.note == "pivot-secret"
    finally:
        await db.close()


async def test_s3_move_idempotent_delete_and_error_translation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import obstore

    monkeypatch.setattr(obstore.store, "S3Store", lambda **_kw: object())

    async def ok_copy(*_a: Any, **_kw: Any) -> None:
        return None

    async def missing_delete(*_a: Any, **_kw: Any) -> None:
        raise FileNotFoundError("already gone")

    async def boom_delete(*_a: Any, **_kw: Any) -> None:
        raise obstore.exceptions.GenericError("delete boom")

    disk = S3Disk(S3Config(bucket="b", endpoint="http://127.0.0.1:9000", allow_http=True))
    monkeypatch.setattr(obstore, "copy_async", ok_copy)
    monkeypatch.setattr(obstore, "delete_async", missing_delete)
    await disk.move("a.txt", "b.txt")

    monkeypatch.setattr(obstore, "delete_async", boom_delete)
    with pytest.raises(StorageError, match="delete boom") as exc_info:
        await disk.move("a.txt", "b.txt")
    assert isinstance(exc_info.value.__cause__, obstore.exceptions.GenericError)


async def test_inertia_preserves_default_and_named_bags_including_collision() -> None:
    @dataclass
    class FakeReq:
        headers: dict[str, str]
        session: Session
        path: str = "/"
        query_string: str = ""

    sess = Session()
    sess.flash_errors({"email": ["Required."], "empty": []})
    sess.flash_errors({"card": ["Declined."]}, bag="billing")
    sess.flash_errors({"code": ["Invalid."]}, bag="coupon")
    payload = await resolve_page_dict(
        Page(component="Checkout"),
        cast(Request, FakeReq(headers={}, session=sess)),
        shared_props={},
        default_version="1",
    )
    assert payload["props"]["errors"] == {
        "email": ["Required."],
        "empty": [],
        "billing": {"card": ["Declined."]},
        "coupon": {"code": ["Invalid."]},
    }

    colliding = Session()
    colliding.flash_errors({"billing": ["Field error."]})
    colliding.flash_errors({"card": ["Bag error."]}, bag="billing")
    payload2 = await resolve_page_dict(
        Page(component="Checkout"),
        cast(Request, FakeReq(headers={}, session=colliding)),
        shared_props={},
        default_version="1",
    )
    assert payload2["props"]["errors"] == {
        "default": {"billing": ["Field error."]},
        "billing": {"card": ["Bag error."]},
    }


async def test_redirect_matching_fragments_ports_and_requestless_response() -> None:
    raw_resp = httpx.Response(302, headers={"Location": "/standalone"})
    TestResponse(raw_resp).assert_redirect("/standalone")

    def routes(r: Router) -> None:
        async def go_frag(_req: Request) -> Response:
            return Response(
                status=302, headers=MutableHeaders({"Location": "http://localhost:80/dash?a=1#sec"})
            )

        async def go_port(_req: Request) -> Response:
            return Response(
                status=302, headers=MutableHeaders({"Location": "http://localhost:8080/dash"})
            )

        r.get("/frag", go_frag)
        r.get("/port", go_port)

    async with TestClient(Options(routes=Routes(bare=routes))) as client:
        (await client.get("/frag")).assert_redirect("/dash?a=1#sec")
        with pytest.raises(AssertionError):
            (await client.get("/frag")).assert_redirect("/dash?a=1")
        with pytest.raises(AssertionError):
            (await client.get("/frag")).assert_redirect("/dash?a=1#other")
        with pytest.raises(AssertionError):
            (await client.get("/port")).assert_redirect("/dash")


async def test_test_client_cookie_scope_duplicates_and_expiry_sync() -> None:
    def routes(r: Router) -> None:
        async def echo(req: Request) -> Response:
            return text(req.headers.get("cookie", ""))

        async def issue(_req: Request) -> Response:
            return text("ok").with_header("Set-Cookie", "sess=old; Path=/; Max-Age=5")

        r.get("/app/page", echo)
        r.get("/other", echo)
        r.get("/issue", issue)

    client = TestClient(Options(routes=Routes(bare=routes)), base_url="http://app.example")
    client.set_cookie("pre", "gone", domain="app.example", path="/")
    client.clear_cookies()
    async with client:
        assert client.cookies == {}
        client.set_cookie("dup", "root", domain="app.example", path="/")
        client.set_cookie("dup", "scoped", domain="app.example", path="/app")
        client.set_cookie("other_host", "no", domain="other.example", path="/")
        res = await client.get("/app/page", cookies={"pref": "dark"})
        assert "dup=scoped" in res.text and "dup=root" in res.text
        assert "other_host=no" not in res.text
        assert "pref=dark" in res.text

        await client.get("/issue")
        client.set_cookie("sess", "manual", domain="app.example", path="/")
        client.travel(timedelta(seconds=30))
        res_after = await client.get("/other")
        assert "sess=manual" in res_after.text


def test_hasher_bcrypt_rounds_bounds() -> None:
    for bad in (3, 32):
        with pytest.raises(ValueError, match="bcrypt rounds"):
            Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=bad))
        with pytest.raises(ValueError, match="bcrypt rounds"):
            Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=10), bcrypt_rounds=bad)
    assert Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=4)).driver == "bcrypt"
    assert Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=31)).driver == "bcrypt"


async def test_command_tester_search_rejects_ambiguous_partial_match() -> None:
    class SearchCmd:
        name = "pick"
        description = "Pick user"

        async def handle(self, c: ConsoleContext) -> int:
            c.search("User", lambda q: [u for u in ("alice", "alex", "bob") if q in u])
            return 0

    app = App(Options(commands=[SearchCmd()]))
    with pytest.raises(AssertionError, match="ambiguous"):
        await CommandTester(app).answer_search("al").run("pick")


async def test_scaffold_cd_quotes_spaces_and_quotes(tmp_path: Path) -> None:
    parent = tmp_path / "My 'Projects' Dir"
    buf = io.StringIO()
    con = Console(
        commands=[NewCommand()],
        console=RichConsole(file=buf, force_terminal=False, no_color=True, width=40),
    )
    code = await con.arun(["new", "demo_q", f"--dir={parent}", "--api"])
    assert code == 0, buf.getvalue()
    cd_line = next(
        line.strip() for line in buf.getvalue().splitlines() if line.strip().startswith("cd ")
    )
    assert shlex.split(cd_line) == ["cd", str(parent / "demo_q")]
