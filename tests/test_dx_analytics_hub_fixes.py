"""Regression tests for Round-3 DX issues from karu-analytics-hub.

Fixed in this branch: HUB-001, HUB-002, HUB-003, HUB-005, HUB-007, HUB-009, HUB-010.
Skipped/preserved intentionally:
- HUB-004: Authenticatable.remember_token() alias is locked in test_dx_blog_seo_fixes.py.
- HUB-006: statement_savepoints=False in db/tx.py is intentional for psycopg3 safety.
- HUB-008: testing=['faker>=33.0'] is a runtime extra; pytest/ruff stay in dependency-groups.
"""

from __future__ import annotations

import ast
import base64
import io
import os
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import httpx
import pytest
from rich.console import Console as RichConsole

from karu import App, Options, Routes, model
from karu._internal.json import SecretStr
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.console.command import ConsoleContext
from karu.db import DialectCapabilityError, QueryEvent, normalize_db_url, open_db
from karu.inertia import InertiaMiddleware, SSRClient
from karu.migrate.commands import SchemaDumpCommand
from karu.pagination import Cursor, cursor_paginate_query
from karu.routing import Router
from karu.testing import CommandResult, HttpFake, TestClient
from karu.web import Request, Response
from karu.web.response import text as text_response


def _pg_url() -> str | None:
    return os.environ.get("KARU_TEST_POSTGRES_URL")


# ---------------------------------------------------------------------------
# HUB-001: Actionable error hint for postgresql+asyncpg / postgres+asyncpg
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", ["postgresql+asyncpg", "postgres+asyncpg"])
def test_hub001_asyncpg_scheme_error_hint(scheme: str) -> None:
    with pytest.raises(DialectCapabilityError) as exc_info:
        normalize_db_url(f"{scheme}://karu:karu@127.0.0.1:55434/analytics_hub")
    msg = str(exc_info.value)
    assert scheme in msg
    assert "psycopg" in msg
    assert "postgresql://" in msg
    assert "postgresql+psycopg://" in msg


def test_hub001_other_unsupported_scheme_unchanged() -> None:
    with pytest.raises(DialectCapabilityError, match=r"^Unsupported database URL scheme: 'mysql'$"):
        normalize_db_url("mysql://user:pass@127.0.0.1/db")


# ---------------------------------------------------------------------------
# HUB-002: Typed cursor encoding/decoding for datetime/date/Decimal/UUID + PG17
# ---------------------------------------------------------------------------


def test_hub002_cursor_typed_round_trip_and_compat() -> None:
    tz_plus2 = timezone(timedelta(hours=2))
    dt_utc = datetime(2026, 12, 20, 9, 30, 15, 123456, tzinfo=UTC)
    dt_off = datetime(2026, 12, 20, 11, 30, 15, tzinfo=tz_plus2)
    dt_naive = datetime(2026, 12, 20, 9, 30, 15)
    d_val = date(2026, 12, 20)
    dec_val = Decimal("12345.6789")
    uid_val = uuid.UUID("12345678-1234-5678-1234-567812345678")
    iso_str = "2026-12-20T09:30:15+00:00"

    cur = Cursor(
        values=(dt_utc, dt_off, dt_naive, d_val, dec_val, uid_val, iso_str, 42),
        points_to_next=True,
    )
    decoded = Cursor.decode(cur.encode())
    assert decoded.values == cur.values
    assert type(decoded.values[0]) is datetime
    assert decoded.values[0].tzinfo == UTC
    assert type(decoded.values[1]) is datetime
    assert decoded.values[1].utcoffset() == timedelta(hours=2)
    assert type(decoded.values[2]) is datetime
    assert decoded.values[2].tzinfo is None
    assert type(decoded.values[3]) is date
    assert type(decoded.values[4]) is Decimal
    assert type(decoded.values[5]) is uuid.UUID
    assert type(decoded.values[6]) is str
    assert type(decoded.values[7]) is int

    # Backwards-compatible with untagged legacy JSON cursors.
    legacy = (
        base64.urlsafe_b64encode(b'{"v":["2026-01-01T00:00:00Z",99],"n":false}')
        .rstrip(b"=")
        .decode("ascii")
    )
    legacy_decoded = Cursor.decode(legacy)
    assert legacy_decoded == Cursor(values=("2026-01-01T00:00:00Z", 99), points_to_next=False)

    # Non-finite Decimal rejected on encode.
    with pytest.raises(ValueError, match="non-finite"):
        Cursor(values=(Decimal("NaN"),)).encode()

    # Malformed tagged payloads rejected on decode.
    for bad_json in (
        b'{"v":[{"__t":"unknown","v":"x"}],"n":true}',
        b'{"v":[{"__t":"dt","v":"not-a-date"}],"n":true}',
        b'{"v":[{"__t":"d","v":"not-a-date"}],"n":true}',
        b'{"v":[{"__t":"dec","v":"not-a-num"}],"n":true}',
        b'{"v":[{"__t":"dec","v":"NaN"}],"n":true}',
        b'{"v":[{"__t":"uuid","v":"bad"}],"n":true}',
        b'{"v":[{"__t":"dt"}],"n":true}',
        b'{"v":[{"__t":"dt","v":123}],"n":true}',
        b'{"v":[{"foo":"bar"}],"n":true}',
    ):
        raw = base64.urlsafe_b64encode(bad_json).rstrip(b"=").decode("ascii")
        with pytest.raises(ValueError, match="Malformed cursor value"):
            Cursor.decode(raw)


async def test_hub002_sqlite_cursor_paginate_with_typed_cursor_boundary() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec("CREATE TABLE ev (id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL)")
        t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
        await db.table("ev").insert_many(
            [{"id": 1, "occurred_at": t1.isoformat()}, {"id": 2, "occurred_at": t2.isoformat()}]
        )
        cur = Cursor(values=(t2, 2), points_to_next=True)
        page = await cursor_paginate_query(
            db.table("ev"),
            order_column="occurred_at",
            direction="desc",
            cursor=cur,
            tie_breaker="id",
            per_page=5,
        )
        assert [r["id"] for r in page.items] == [1]
    finally:
        await db.close()


async def test_hub002_postgres_timestamptz_cursor_pagination() -> None:
    pg_url = _pg_url()
    if not pg_url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")

    tbl = f"hub002_events_{uuid.uuid4().hex[:8]}"

    @model.dataclass(kw_only=True, slots=True, table=tbl)
    class _MetricEvent(model.Model):
        id: Annotated[int, model.pk()]
        occurred_at: datetime
        event_day: date
        amount: Decimal
        trace_id: uuid.UUID

    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        await db.exec(
            f"""
            CREATE TABLE {tbl} (
                id BIGINT PRIMARY KEY,
                occurred_at TIMESTAMPTZ NOT NULL,
                event_day DATE NOT NULL,
                amount NUMERIC(12, 4) NOT NULL,
                trace_id UUID NOT NULL
            )
            """
        )
        base = datetime(2026, 12, 20, 8, 0, 0, tzinfo=UTC)
        rows = [
            (1, base, date(2026, 12, 16), Decimal("10.0000")),
            (2, base + timedelta(minutes=1), date(2026, 12, 17), Decimal("20.0000")),
            # Deliberate timestamp tie to exercise tie_breaker="id".
            (3, base + timedelta(minutes=1), date(2026, 12, 18), Decimal("30.0000")),
            (4, base + timedelta(minutes=2), date(2026, 12, 19), Decimal("40.0000")),
            (5, base + timedelta(minutes=3), date(2026, 12, 20), Decimal("50.0000")),
        ]
        for idx, ts, day, amt in rows:
            await db.table(tbl).insert(
                {
                    "id": idx,
                    "occurred_at": ts,
                    "event_day": day,
                    "amount": amt,
                    "trace_id": uuid.UUID(int=idx),
                }
            )

        p1 = await model.query(_MetricEvent, db=db).cursor_paginate(
            order_column="occurred_at", direction="desc", tie_breaker="id", per_page=2
        )
        assert [e.id for e in p1.items] == [5, 4]
        assert p1.next_cursor is not None
        assert p1.prev_cursor is None

        p2 = await model.query(_MetricEvent, db=db).cursor_paginate(
            order_column="occurred_at",
            direction="desc",
            tie_breaker="id",
            cursor=p1.next_cursor,
            per_page=2,
        )
        assert [e.id for e in p2.items] == [3, 2]
        assert p2.next_cursor is not None
        assert p2.prev_cursor is not None

        p3 = await model.query(_MetricEvent, db=db).cursor_paginate(
            order_column="occurred_at",
            direction="desc",
            tie_breaker="id",
            cursor=p2.next_cursor,
            per_page=2,
        )
        assert [e.id for e in p3.items] == [1]
        assert p3.next_cursor is None
        assert p3.prev_cursor is not None

        back2 = await model.query(_MetricEvent, db=db).cursor_paginate(
            order_column="occurred_at",
            direction="desc",
            tie_breaker="id",
            cursor=p3.prev_cursor,
            per_page=2,
        )
        assert [e.id for e in back2.items] == [3, 2]

        # Also exercise DATE, NUMERIC, and UUID boundary round-trips on PG17.
        for col in ("event_day", "amount", "trace_id"):
            cp1 = await model.query(_MetricEvent, db=db).cursor_paginate(
                order_column=col, direction="desc", tie_breaker="id", per_page=2
            )
            cp2 = await model.query(_MetricEvent, db=db).cursor_paginate(
                order_column=col,
                direction="desc",
                tie_breaker="id",
                cursor=cp1.next_cursor,
                per_page=2,
            )
            assert [e.id for e in cp1.items] == [5, 4]
            assert [e.id for e in cp2.items] == [3, 2]
    finally:
        await db.exec(f"DROP TABLE IF EXISTS {tbl}")
        await db.close()


# ---------------------------------------------------------------------------
# HUB-003: schema:dump --stdout does not wrap lines at 80 columns
# ---------------------------------------------------------------------------


async def test_hub003_schema_dump_stdout_does_not_wrap() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec(
            "CREATE TABLE organizations_with_a_very_long_table_name "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, display_label TEXT NOT NULL)"
        )
        await db.exec(
            "CREATE TABLE metrics_events_with_long_name ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "organization_id INTEGER NOT NULL "
            "REFERENCES organizations_with_a_very_long_table_name(id)"
            ")"
        )
        app = App(Options(env=read_testing_env(), db=db))
        buf = io.StringIO()
        ctx = ConsoleContext(
            app=app,
            args=("--stdout",),
            console=RichConsole(file=buf, width=80, force_terminal=False, no_color=True),
        )
        code = await SchemaDumpCommand().handle(ctx)
        assert code == 0
        out = buf.getvalue()
        assert "REFERENCES organizations_with_a_very_long_table_name (id)" in out
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# HUB-005: Response.with_vary() deduplicates case-insensitively
# ---------------------------------------------------------------------------


async def test_hub005_vary_header_deduplicated() -> None:
    r = (
        text_response("ok")
        .with_header("Vary", "Accept-Encoding")
        .with_vary("X-Inertia")
        .with_vary("x-inertia")
        .with_vary("Origin, accept-encoding, X-INERTIA")
    )
    assert r.headers.get("vary") == "Accept-Encoding, X-Inertia, Origin"

    def web(router: Router) -> None:
        async def external_docs(req: Request) -> Response:
            return req.app.inertia.location("https://example.com/docs", r=req)

        router.get("/external/docs", external_docs)

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(web=web),
            middleware=lambda stacks: stacks.web.append(InertiaMiddleware()),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/external/docs", headers={"X-Inertia": "true"})
        resp.assert_status(409)
        assert resp.headers.get("x-inertia-location") == "https://example.com/docs"
        assert resp.headers.get("vary") == "X-Inertia"


# ---------------------------------------------------------------------------
# HUB-007: SSRClient honors ambient HttpFake without explicit transport=
# ---------------------------------------------------------------------------


async def test_hub007_ssr_client_honors_ambient_http_fake() -> None:
    client = SSRClient("http://127.0.0.1:13714/render")
    with HttpFake() as fake:
        fake.prevent_stray_requests().fake(
            "http://127.0.0.1:13714/render",
            HttpFake.response(json={"head": ["<title>SSR</title>"], "body": "<div>ok</div>"}),
        )
        res = await client.render({"component": "Home", "props": {}})
        assert res is not None
        assert res.head == ("<title>SSR</title>",)
        assert res.body == "<div>ok</div>"
        fake.assert_sent_count(1)

    # Explicit transport overrides ambient HttpFake.
    async def _explicit(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"head": [], "body": "<span>explicit</span>"})

    explicit_client = SSRClient(
        "http://127.0.0.1:13714/render", transport=httpx.MockTransport(_explicit)
    )
    with HttpFake() as fake:
        fake.prevent_stray_requests()
        res2 = await explicit_client.render({"component": "Home", "props": {}})
        assert res2 is not None and res2.body == "<span>explicit</span>"
        fake.assert_nothing_sent()


def test_hub007_ssr_module_does_not_import_testing() -> None:
    ssr_path = Path("packages/karu/src/karu/inertia/ssr.py")
    tree = ast.parse(ssr_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("karu.testing")
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("karu.testing")


# ---------------------------------------------------------------------------
# HUB-009: HasOneOfMany eager loader uses ROW_NUMBER() windowing
# ---------------------------------------------------------------------------


@model.dataclass(kw_only=True, slots=True, table="hub_projects")
class _HubProject(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    latest_report: Annotated[
        _HubReport | None,
        model.HasOneOfMany(
            target=lambda: _HubReport,
            foreign_key="project_id",
            order_by="recorded_at",
            direction="desc",
        ),
    ] = None
    earliest_report: Annotated[
        _HubReport | None,
        model.HasOneOfMany(
            target=lambda: _HubReport,
            foreign_key="project_id",
            order_by="recorded_at",
            direction="asc",
        ),
    ] = None


@model.dataclass(kw_only=True, slots=True, table="hub_reports")
class _HubReport(model.Model):
    id: Annotated[int | None, model.pk()] = None
    project_id: int
    title: str
    recorded_at: str
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


async def test_hub009_has_one_of_many_uses_row_number_sqlite() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    events: list[QueryEvent] = []
    db.on_query(events.append)
    try:
        await db.exec("CREATE TABLE hub_projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        await db.exec(
            "CREATE TABLE hub_reports ("
            "id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, title TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL, deleted_at TEXT)"
        )
        p1 = await model.create(_HubProject, {"id": 1, "name": "Alpha"}, db=db)
        p2 = await model.create(_HubProject, {"id": 2, "name": "Beta"}, db=db)
        await model.create(_HubProject, {"id": 3, "name": "Empty"}, db=db)
        await model.create(
            _HubReport,
            {"id": 10, "project_id": p1.id, "title": "first", "recorded_at": "2026-01-01"},
            db=db,
        )
        await model.create(
            _HubReport,
            {"id": 11, "project_id": p1.id, "title": "tie-a", "recorded_at": "2026-01-02"},
            db=db,
        )
        await model.create(
            _HubReport,
            {"id": 12, "project_id": p1.id, "title": "tie-b", "recorded_at": "2026-01-02"},
            db=db,
        )
        await model.create(
            _HubReport,
            {
                "id": 13,
                "project_id": p1.id,
                "title": "deleted",
                "recorded_at": "2026-01-03",
                "deleted_at": datetime(2026, 1, 4, tzinfo=UTC),
            },
            db=db,
        )
        await model.create(
            _HubReport,
            {"id": 20, "project_id": p2.id, "title": "only", "recorded_at": "2026-02-01"},
            db=db,
        )

        events.clear()
        projects = await (
            model.query(_HubProject, db=db)
            .with_("latest_report", "earliest_report")
            .order_by("id")
            .get()
        )
        assert len(events) == 3  # 1 parent + 1 latest + 1 earliest
        assert "ROW_NUMBER()" in events[1].sql.upper()
        assert "OVER" in events[1].sql.upper()
        assert "ROW_NUMBER()" in events[2].sql.upper()
        assert [p.latest_report.title if p.latest_report else None for p in projects] == [
            "tie-b",
            "only",
            None,
        ]
        assert [p.earliest_report.title if p.earliest_report else None for p in projects] == [
            "first",
            "only",
            None,
        ]
        # Verify limit constraint fallback path still works.
        constrained = await (
            model.query(_HubProject, db=db)
            .with_where("latest_report", lambda q: q.limit(1))
            .where("id", 1)
            .get()
        )
        assert constrained[0].latest_report is not None
    finally:
        await db.close()


@model.dataclass(kw_only=True, slots=True, table="hub009_pg_projects")
class _PgProject(model.Model):
    id: Annotated[int, model.pk()]
    name: str
    latest_report: Annotated[
        _PgReport | None,
        model.HasOneOfMany(
            target=lambda: _PgReport,
            foreign_key="project_id",
            order_by="recorded_at",
            direction="desc",
        ),
    ] = None


@model.dataclass(kw_only=True, slots=True, table="hub009_pg_reports")
class _PgReport(model.Model):
    id: Annotated[int, model.pk()]
    project_id: int
    title: str
    recorded_at: datetime


async def test_hub009_has_one_of_many_postgres() -> None:
    pg_url = _pg_url()
    if not pg_url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")

    p_tbl = "hub009_pg_projects"
    r_tbl = "hub009_pg_reports"

    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    events: list[QueryEvent] = []
    db.on_query(events.append)
    try:
        await db.exec(f"DROP TABLE IF EXISTS {r_tbl}")
        await db.exec(f"DROP TABLE IF EXISTS {p_tbl}")
        await db.exec(f"CREATE TABLE {p_tbl} (id BIGINT PRIMARY KEY, name TEXT NOT NULL)")
        await db.exec(
            f"CREATE TABLE {r_tbl} ("
            "id BIGINT PRIMARY KEY, project_id BIGINT NOT NULL, title TEXT NOT NULL, "
            "recorded_at TIMESTAMPTZ NOT NULL)"
        )
        await model.create(_PgProject, {"id": 1, "name": "Alpha"}, db=db)
        await model.create(_PgProject, {"id": 2, "name": "Empty"}, db=db)
        t0 = datetime(2026, 12, 1, tzinfo=UTC)
        await model.create(
            _PgReport, {"id": 1, "project_id": 1, "title": "old", "recorded_at": t0}, db=db
        )
        await model.create(
            _PgReport,
            {"id": 2, "project_id": 1, "title": "tie-1", "recorded_at": t0 + timedelta(days=1)},
            db=db,
        )
        await model.create(
            _PgReport,
            {"id": 3, "project_id": 1, "title": "tie-2", "recorded_at": t0 + timedelta(days=1)},
            db=db,
        )
        events.clear()
        rows = await model.query(_PgProject, db=db).with_("latest_report").order_by("id").get()
        assert len(events) == 2
        assert "ROW_NUMBER()" in events[1].sql.upper()
        assert [r.latest_report.title if r.latest_report else None for r in rows] == [
            "tie-2",
            None,
        ]
    finally:
        await db.exec(f"DROP TABLE IF EXISTS {r_tbl}")
        await db.exec(f"DROP TABLE IF EXISTS {p_tbl}")
        await db.close()


# ---------------------------------------------------------------------------
# HUB-010: TestResponse.inertia_page() and CommandResult.assert_success()
# ---------------------------------------------------------------------------


async def test_hub010_inertia_page_and_assert_success(tmp_path: Path) -> None:
    (tmp_path / "app.html").write_text(
        "<!doctype html><html><body>{{ inertia_body }}</body></html>",
        encoding="utf-8",
    )

    def web(router: Router) -> None:
        async def dashboard(req: Request) -> Response:
            return await req.app.inertia.render(req, "Dashboard", {"count": 7})

        router.get("/dashboard", dashboard)

    app = App(Options(env=read_testing_env(), routes=Routes(web=web), views_path=str(tmp_path)))
    async with TestClient(app) as client:
        xhr = await client.get("/dashboard", headers={"X-Inertia": "true"})
        xhr.assert_ok()
        page_json = xhr.inertia_page()
        assert page_json["component"] == "Dashboard"
        assert page_json["props"]["count"] == 7

        html_resp = await client.get("/dashboard")
        html_resp.assert_ok()
        page_html = html_resp.inertia_page()
        assert page_html["component"] == "Dashboard"
        assert page_html["props"]["count"] == 7

    ok_res = CommandResult(exit_code=0, output="all good")
    assert ok_res.assert_success() is ok_res

    bad_res = CommandResult(exit_code=2, output="boom details")
    with pytest.raises(AssertionError, match=r"(?s)got 2.*boom details"):
        bad_res.assert_success()
