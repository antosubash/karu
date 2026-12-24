"""Regression tests for Round-3 DX issues from karu-helpdesk-ssr (HELP-002..HELP-011).

Note: HELP-001 (wants_json_accept("*/*") == True) is intentionally preserved and locked by
tests/frontend/test_inertia_shop.py.
"""

from __future__ import annotations

import io
import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import MISSING, BaseModel
from rich.console import Console as RichConsole
from starlette.datastructures import UploadFile

from karu import Options, Routes
from karu.config.env import Env, read_testing_env
from karu.console import help_text, parse_params
from karu.console.builtin import InfoCommand, RouteListCommand, default_commands
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.event.commands import EventListCommand
from karu.middleware.input import DEFAULT_TRIM_EXCEPT, TrimStrings
from karu.migrate import Migration
from karu.migrate.commands import (
    MakeMigrationCommand,
    MigrateCommand,
    MigrateStatusCommand,
)
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.schema import Schema
from karu.testing import TestClient, fake_image
from karu.validation import (
    DEFAULT_DONT_FLASH,
    FileRule,
    ImageRule,
    In,
    ValidationContext,
    ValidationError,
    field,
    scrub_old_input,
    sniff_mime,
    validate,
)
from karu.view.commands import VendorPublishCommand
from karu.web import Request, Response
from karu.web.response import text as text_response


def _console_ctx(
    app: Any,
    args: tuple[str, ...] = (),
    *,
    width: int = 80,
    force_terminal: bool = False,
    command: Any,
) -> tuple[ConsoleContext, io.StringIO]:
    buf = io.StringIO()
    ctx = ConsoleContext(
        app=app,
        params=parse_params(command, args),
        console=RichConsole(file=buf, width=width, force_terminal=force_terminal, no_color=True),
    )
    return ctx, buf


# ---------------------------------------------------------------------------
# HELP-002: fake_image() PNG CRC-32 and container framing checks
# ---------------------------------------------------------------------------


def test_fake_images_have_valid_crcs_and_framing() -> None:
    _, png_bytes, png_mime = fake_image("x.png")
    assert png_mime == "image/png"
    assert sniff_mime(png_bytes) == "image/png"
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    chunks: list[str] = []
    pos = 8
    while pos < len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        chunk_data = png_bytes[pos + 8 : pos + 8 + length]
        stored_crc = struct.unpack(">I", png_bytes[pos + 8 + length : pos + 12 + length])[0]
        computed_crc = zlib.crc32(ctype + chunk_data) & 0xFFFFFFFF
        assert stored_crc == computed_crc, (
            f"PNG chunk {ctype!r} CRC mismatch: "
            f"stored={stored_crc:#x} != computed={computed_crc:#x}"
        )
        chunks.append(ctype.decode("ascii"))
        pos += 12 + length
    assert pos == len(png_bytes)
    assert chunks == ["IHDR", "IDAT", "IEND"]

    for ext in ("jpg", "jpeg"):
        _, jpg_bytes, jpg_mime = fake_image(f"x.{ext}")
        assert jpg_mime == "image/jpeg"
        assert sniff_mime(jpg_bytes) == "image/jpeg"
        assert jpg_bytes.startswith(b"\xff\xd8\xff\xe0")
        assert jpg_bytes.endswith(b"\xff\xd9")
        app0_len = struct.unpack(">H", jpg_bytes[4:6])[0]
        assert 4 + app0_len + 2 == len(jpg_bytes)

    _, gif_bytes, gif_mime = fake_image("x.gif")
    assert gif_mime == "image/gif"
    assert sniff_mime(gif_bytes) == "image/gif"
    assert gif_bytes.startswith(b"GIF89a")
    assert gif_bytes.endswith(b";")

    _, webp_bytes, webp_mime = fake_image("x.webp")
    assert webp_mime == "image/webp"
    assert sniff_mime(webp_bytes) == "image/webp"
    riff_size = struct.unpack("<I", webp_bytes[4:8])[0]
    vp8_size = struct.unpack("<I", webp_bytes[16:20])[0]
    assert riff_size + 8 == len(webp_bytes)
    assert vp8_size + 20 == len(webp_bytes)


# ---------------------------------------------------------------------------
# HELP-003: FileRule / ImageRule treat unselected empty browser upload as absent
# ---------------------------------------------------------------------------


async def test_file_and_image_rules_handle_empty_browser_uploads() -> None:
    ctx = ValidationContext(field_path="attachment")
    file_rule = FileRule(mimes=("image/png",))
    image_rule = ImageRule()

    empty_file_input = UploadFile(file=io.BytesIO(b""), filename="")
    assert await file_rule.check(empty_file_input, ctx) == []
    assert empty_file_input.file.tell() == 0

    empty_image_input = UploadFile(file=io.BytesIO(b""), filename="")
    assert await image_rule.check(empty_image_input, ctx) == []
    assert empty_image_input.file.tell() == 0

    # Non-empty upload with empty filename MUST still be rejected and rewound.
    non_empty_anon = UploadFile(file=io.BytesIO(b"not-a-png"), filename="")
    assert await file_rule.check(non_empty_anon, ctx)
    assert non_empty_anon.file.tell() == 0
    assert await image_rule.check(non_empty_anon, ctx)

    # Genuinely empty upload with a real filename MUST still be rejected.
    named_empty = UploadFile(file=io.BytesIO(b""), filename="empty.png")
    assert await file_rule.check(named_empty, ctx)
    assert await image_rule.check(named_empty, ctx)

    # Raw empty bytes MUST still be rejected.
    assert await file_rule.check(b"", ctx)


# ---------------------------------------------------------------------------
# HELP-004: Phase 2 rules see Pydantic defaults on partial mappings
# ---------------------------------------------------------------------------


async def test_merges_pydantic_defaults_without_clobbering_none_or_unset() -> None:
    seen_ctx: dict[str, Any] = {}

    class _TagAttachForm(BaseModel):
        title: str
        new_tag_color: str = "teal"
        note: str | MISSING = MISSING

        @classmethod
        def rules(cls) -> tuple[Any, ...]:
            return (
                field("new_tag_color", In(("slate", "teal"))),
                field(
                    "note", lambda val, ctx: seen_ctx.update({"val": val, "data": dict(ctx.data)})
                ),
            )

    # Omitted default field uses "teal"; omitted MISSING field stays absent.
    parsed = await validate(_TagAttachForm, {"title": "Docs"})
    assert parsed.new_tag_color == "teal"
    assert parsed.note is MISSING
    assert seen_ctx["val"] is None
    assert "note" not in seen_ctx["data"]
    assert seen_ctx["data"]["new_tag_color"] == "teal"

    # When another field fails Phase 2, flashed old_input keeps only submitted keys.
    with pytest.raises(ValidationError) as fail_exc:
        await validate(_TagAttachForm, {"title": "bad"}, field("title", In(("good",))))
    assert "title" in fail_exc.value.errors
    assert "new_tag_color" not in fail_exc.value.old_input

    # Explicitly supplied None MUST NOT be overwritten by a Pydantic default.
    class _NullableDefaultForm(BaseModel):
        new_tag_color: str | None = "teal"

    captured_explicit_none: list[Any] = []
    with pytest.raises(ValidationError) as none_exc:
        await validate(
            _NullableDefaultForm,
            {"new_tag_color": None},
            field(
                "new_tag_color",
                lambda v, _ctx: captured_explicit_none.append(v),
                lambda v, _ctx: v is not None,
            ),
        )
    assert captured_explicit_none == [None]
    assert "new_tag_color" in none_exc.value.errors


# ---------------------------------------------------------------------------
# HELP-005: migrate:status keeps Status and Batch readable at 80 columns
# ---------------------------------------------------------------------------


async def test_migrate_status_columns_readable_at_80_cols_tty(tmp_path: Path) -> None:
    async def _up1(s: Schema) -> None:
        await s.create("helpdesk_users", lambda t: t.id())

    async def _up2(s: Schema) -> None:
        await s.create("helpdesk_ticket_attachments", lambda t: t.id())

    db_file = tmp_path / "helpdesk.db"
    env = Env(
        read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_file}"}).as_dict(),
        root=tmp_path,
    )
    m1 = Migration(name="m20261220100001_create_helpdesk_core_tables", up=_up1)
    m2 = Migration(name="m20261220100002_create_ticket_attachments_table", up=_up2)

    async with TestClient(Options(env=env, migrations=(m1, m2))) as client:
        ctx_run, _ = _console_ctx(client.app, command=MigrateCommand())
        assert await MigrateCommand().handle(ctx_run) == 0

    async def _up3(s: Schema) -> None:
        await s.create("helpdesk_tags", lambda t: t.id())

    m3 = Migration(name="m20261220100003_create_helpdesk_tags_table", up=_up3)
    async with TestClient(Options(env=env, migrations=(m1, m2, m3))) as client:
        ctx_tty, buf_tty = _console_ctx(
            client.app, width=80, force_terminal=True, command=MigrateStatusCommand()
        )
        assert await MigrateStatusCommand().handle(ctx_tty) == 0
        out = buf_tty.getvalue()
        assert "Status" in out
        assert "Batch" in out
        assert "Ran" in out
        assert "Pending" in out
        assert " 1 " in out


# ---------------------------------------------------------------------------
# HELP-006: DEFAULT_DONT_FLASH includes _token and _method
# ---------------------------------------------------------------------------


def test_default_dont_flash_excludes_csrf_token_and_method() -> None:
    assert "_token" in DEFAULT_DONT_FLASH
    assert "_method" in DEFAULT_DONT_FLASH
    cleaned = scrub_old_input({"_token": "csrf-val", "_method": "PATCH", "email": "a@b.com"})
    assert cleaned == {"email": "a@b.com"}


# ---------------------------------------------------------------------------
# HELP-007: --ssr scaffold .env.example MAIL_* hints and smoke assertion
# ---------------------------------------------------------------------------


def test_ssr_scaffold_env_mail_hints_and_smoke_assertion(tmp_path: Path) -> None:
    target = scaffold_app("helpdesk_check", dest_dir=tmp_path, ssr=True)
    env_example = (target / ".env.example").read_text(encoding="utf-8")
    for line in (
        "# MAIL_MAILER=log",
        "# MAIL_HOST=127.0.0.1",
        "# MAIL_PORT=587",
        "# MAIL_START_TLS=false",
        "# MAIL_FROM_ADDRESS=noreply@example.com",
        "# MAIL_FROM_NAME=helpdesk_check",
    ):
        assert line in env_example

    smoke = (target / "tests" / "feature" / "test_home.py").read_text(encoding="utf-8")
    assert 'home.assert_dont_see(\'name="_token" value=""\')' in smoke
    assert "home.assert_dont_see('value=\"\"')" not in smoke


# ---------------------------------------------------------------------------
# HELP-008: info Routes count reconciles synthetic /up health route
# ---------------------------------------------------------------------------


async def test_info_route_count_matches_route_list() -> None:
    def _web(router: Router) -> None:
        async def home(request: Request) -> Response:
            del request
            return text_response("ok")

        router.get("/", home).name("home")

    async with TestClient(Options(routes=Routes(web=_web, health="/up"))) as client:
        ctx_info, buf_info = _console_ctx(client.app, command=InfoCommand())
        assert await InfoCommand().handle(ctx_info) == 0
        assert "1 (+1 /up)" in buf_info.getvalue()

        ctx_rl, buf_rl = _console_ctx(client.app, ("--json",), command=RouteListCommand())
        assert await RouteListCommand().handle(ctx_rl) == 0
        assert len(json.loads(buf_rl.getvalue())) == 2

    async with TestClient(Options(routes=Routes(web=_web, health=None))) as client:
        ctx_info, buf_info = _console_ctx(client.app, command=InfoCommand())
        assert await InfoCommand().handle(ctx_info) == 0
        assert "(+1" not in buf_info.getvalue()
        assert "Routes" in buf_info.getvalue()

        ctx_rl, buf_rl = _console_ctx(client.app, ("--json",), command=RouteListCommand())
        assert await RouteListCommand().handle(ctx_rl) == 0
        assert len(json.loads(buf_rl.getvalue())) == 1


# ---------------------------------------------------------------------------
# HELP-009: make:migration prints registration reminder
# ---------------------------------------------------------------------------


async def test_make_migration_reminds_to_register(tmp_path: Path) -> None:
    ctx, buf = _console_ctx(
        None, ("CreateTicketsTable", "--dir", str(tmp_path)), command=MakeMigrationCommand()
    )
    assert await MakeMigrationCommand().handle(ctx) == 0
    out = buf.getvalue()
    assert "MIGRATION" in out
    assert "Options(migrations=" in out


# ---------------------------------------------------------------------------
# HELP-010: VendorPublishCommand and EventListCommand define usage strings
# ---------------------------------------------------------------------------


async def test_vendor_publish_and_event_list_usage() -> None:
    assert "--namespace" in help_text(VendorPublishCommand())
    assert "--json" in help_text(EventListCommand())

    buf = io.StringIO()
    cli = Console(
        app=None,
        defaults=default_commands(),
        console=RichConsole(file=buf, width=120, force_terminal=False, no_color=True),
    )
    assert await cli.arun(["help", "vendor:publish"]) == 0
    vp_help = buf.getvalue()
    assert "Usage: vendor:publish [OPTIONS]" in vp_help and "--namespace" in vp_help

    buf.seek(0)
    buf.truncate(0)
    assert await cli.arun(["help", "event:list"]) == 0
    assert "--json" in buf.getvalue()


# ---------------------------------------------------------------------------
# HELP-011: DEFAULT_TRIM_EXCEPT includes new_password and confirmation
# ---------------------------------------------------------------------------


def test_default_trim_except_preserves_new_password_spaces() -> None:
    assert "new_password" in DEFAULT_TRIM_EXCEPT
    assert "new_password_confirmation" in DEFAULT_TRIM_EXCEPT
    trim = TrimStrings()
    assert trim._transform("new_password", "  secret  ") == "  secret  "
    assert trim._transform("form.new_password_confirmation", "  secret  ") == "  secret  "
    assert trim._transform("username", "  alice  ") == "alice"
