"""Tests for new make:* CLI generators and docs:search command/helper."""

from __future__ import annotations

import ast
import io
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest
from rich.console import Console as RichConsole

from karu.console.builtin import default_commands, standalone_commands
from karu.console.runner import Console
from karu.docs import read_doc, search_docs


async def _run_console(args: list[str], *, standalone: bool = False) -> tuple[int, str]:
    buf = io.StringIO()
    rich_con = RichConsole(file=buf, force_terminal=False, no_color=True, width=160)
    cmds = standalone_commands() if standalone else default_commands()
    runner = Console(console=rich_con, defaults=cmds)
    code = await runner.arun(args, enter_app=False)
    return code, buf.getvalue()


async def test_make_notification_workflow_and_mail_generate_valid_python(
    tmp_path: Path,
) -> None:
    cases = (
        ("make:notification", "InvoicePaid", "app/notifications/invoice_paid.py", "Notification"),
        ("make:workflow", "OrderFulfillment", "app/workflows/order_fulfillment.py", "Workflow"),
        ("make:mail", "WelcomeEmail", "app/mails/welcome_email.py", "Email"),
    )
    for cmd, cls_name, rel_path, expected_token in cases:
        out_dir = tmp_path / Path(rel_path).parent
        code, output = await _run_console([cmd, cls_name, f"--dir={out_dir}"])
        assert code == 0, output
        generated = tmp_path / rel_path
        assert generated.is_file(), f"Expected {generated} to exist"
        source = generated.read_text(encoding="utf-8")
        ast.parse(source, filename=str(generated))
        assert f"class {cls_name}" in source
        assert expected_token in source


@pytest.mark.docs
async def test_docs_search_helper_and_cli_command() -> None:
    hits = search_docs("UnitScope", limit=5)
    assert hits
    assert len(hits) <= 5
    assert all(hit.doc.endswith(".md") and hit.line_number >= 1 and hit.snippet for hit in hits)
    assert all("Inside an active UnitScope" not in hit.heading for hit in hits)

    assert search_docs("   ") == []
    assert search_docs("UnitScope", limit=0) == []

    code, output = await _run_console(["docs:search", "UnitScope", "--limit=3"], standalone=True)
    assert code == 0, output
    hit_lines = [line for line in output.splitlines() if ".md:" in line]
    assert 1 <= len(hit_lines) <= 3

    code_empty, output_empty = await _run_console(["docs:search"], standalone=True)
    assert code_empty == 2
    assert "Usage:" in output_empty

    code_none, output_none = await _run_console(
        ["docs:search", "zzzz_nonexistent_karu_token_9999"], standalone=True
    )
    assert code_none == 0
    assert "No documentation matches" in output_none

    for bad_limit in ("--limit=0", "--limit=-1", "--limit=abc"):
        bad_code, _ = await _run_console(["docs:search", "UnitScope", bad_limit], standalone=True)
        assert bad_code == 2

    flag_code, flag_output = await _run_console(
        ["docs:search", "--", "--karu-source"], standalone=True
    )
    assert flag_code == 0, flag_output
    assert "--karu-source" in flag_output


@pytest.mark.docs
def test_cli_entrypoint_registers_docs_search_and_all_standalone_commands() -> None:
    from click.testing import CliRunner

    from karu.cli import main

    expected = {cmd.name for cmd in standalone_commands()}
    assert expected <= set(main.commands), (
        f"Missing standalone CLI commands: {expected - set(main.commands)}"
    )

    runner = CliRunner()
    res = runner.invoke(main, ["docs:search", "workflow", "--limit=3"])
    assert res.exit_code == 0, res.output
    hit_lines = [line for line in res.output.splitlines() if ".md:" in line]
    assert 1 <= len(hit_lines) <= 3

    spaced_res = runner.invoke(main, ["docs:search", "workflow", "--limit", "3"])
    assert spaced_res.exit_code == 0, spaced_res.output
    spaced_hits = [line for line in spaced_res.output.splitlines() if ".md:" in line]
    assert 1 <= len(spaced_hits) <= 3

    multi_res = runner.invoke(main, ["docs:search", "durable", "workflow"])
    assert multi_res.exit_code == 0, multi_res.output
    assert any(".md:" in line for line in multi_res.output.splitlines())

    empty_res = runner.invoke(main, ["docs:search"])
    assert empty_res.exit_code == 2
    assert "Usage:" in empty_res.output

    bad_res = runner.invoke(main, ["docs:search", "workflow", "--limit=0"])
    assert bad_res.exit_code == 2

    flag_res = runner.invoke(main, ["docs:search", "--", "--karu-source"])
    assert flag_res.exit_code == 0, flag_res.output
    assert "--karu-source" in flag_res.output

    limit_override_res = runner.invoke(main, ["docs:search", "--limit=3", "--", "--limit=0"])
    assert limit_override_res.exit_code == 0, limit_override_res.output

    limit_only_after_sep = runner.invoke(main, ["docs:search", "--", "--limit=0"])
    assert limit_only_after_sep.exit_code == 0, limit_only_after_sep.output

    isolated_after_sep = runner.invoke(main, ["docs:search", "--", "--isolated=bad"])
    assert isolated_after_sep.exit_code == 0, isolated_after_sep.output

    force_after_sep = runner.invoke(main, ["docs:search", "--", "--force"])
    assert force_after_sep.exit_code == 0, force_after_sep.output
    assert "--force" in force_after_sep.output

    help_query_res = runner.invoke(main, ["docs:search", "--", "--help"])
    assert help_query_res.exit_code == 0, help_query_res.output
    assert "Usage: docs:search" not in help_query_res.output


@pytest.mark.docs
def test_installed_add_on_guides_are_searched_and_read() -> None:
    assert read_doc("karu-contrib.md").startswith("# karu-contrib")
    assert any(hit.doc == "karu-contrib.md" for hit in search_docs("karu-contrib", limit=50))


@pytest.mark.docs
def test_add_on_guide_of_a_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> None:
        raise PackageNotFoundError(name)

    monkeypatch.setattr("karu.docs.metadata", missing)
    with pytest.raises(FileNotFoundError, match="uv add karu-contrib"):
        read_doc("karu-contrib.md")
    assert all(not hit.doc.startswith("karu-") for hit in search_docs("contrib", limit=50))


@pytest.mark.docs
async def test_entry_point_docs_discovery_read_search_and_error_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karu.docs import list_docs

    addon_dir = tmp_path / "my_addon_docs"
    addon_dir.mkdir()
    (addon_dir / "guide.md").write_text(
        "# My Addon Guide\n\nUniqueEntryPointToken12345 explains custom widgets.\n",
        encoding="utf-8",
    )
    (addon_dir / "notes.txt").write_text("ignored non-markdown file", encoding="utf-8")

    direct_dir = tmp_path / "direct_docs"
    direct_dir.mkdir()
    (direct_dir / "ref.md").write_text("# Direct Ref\n\nDirectPathToken67890.\n", encoding="utf-8")

    class _FakeEntryPoint:
        def __init__(self, name: str, loader: object) -> None:
            self.name = name
            self._loader = loader

        def load(self) -> object:
            if isinstance(self._loader, Exception):
                raise self._loader
            return self._loader

    def _broken_callable() -> Path:
        raise RuntimeError("boom inside callable")

    fake_eps = [
        _FakeEntryPoint("my-addon", lambda: addon_dir),
        _FakeEntryPoint("direct-addon", direct_dir),
        _FakeEntryPoint("broken-load", ImportError("missing dependency")),
        _FakeEntryPoint("broken-call", _broken_callable),
        _FakeEntryPoint("not-a-dir", tmp_path / "does-not-exist"),
        _FakeEntryPoint("../evil", lambda: addon_dir),
    ]

    monkeypatch.setattr(
        "karu.docs.entry_points",
        lambda *, group="": fake_eps if group == "karu.docs" else [],
    )

    docs = list_docs()
    assert "my-addon/guide.md" in docs
    assert "direct-addon/ref.md" in docs
    assert "my-addon/notes.txt" not in docs
    assert not any("evil" in d or "broken" in d for d in docs)

    assert "UniqueEntryPointToken12345" in read_doc("my-addon/guide.md")
    assert "DirectPathToken67890" in read_doc("direct-addon/ref.md")

    with pytest.raises(FileNotFoundError):
        read_doc("my-addon/missing.md")

    hits = search_docs("UniqueEntryPointToken12345", limit=5)
    assert len(hits) == 1
    assert hits[0].doc == "my-addon/guide.md"
    assert hits[0].heading == "My Addon Guide"

    code, output = await _run_console(
        ["docs:search", "DirectPathToken67890", "--limit=3"], standalone=True
    )
    assert code == 0, output
    assert "direct-addon/ref.md" in output

    read_code, read_out = await _run_console(["docs:read", "my-addon/guide.md"], standalone=True)
    assert read_code == 0, read_out
    assert "UniqueEntryPointToken12345" in read_out


@pytest.mark.docs
async def test_docs_read_command_sections_and_errors() -> None:
    from karu.docs import extract_doc_sections

    sample = (
        "# Top Guide\n\nIntro\n\n"
        "## Auth\nAuth overview.\n\n"
        "### Auth Tokens\nToken details.\n\n"
        "```python\n## Not a heading\n```\n\n"
        "## Storage\nStorage details.\n"
    )
    sections, headings = extract_doc_sections(sample, "auth")
    assert len(sections) == 1
    assert "Auth overview." in sections[0]
    assert "### Auth Tokens" in sections[0]
    assert "## Storage" not in sections[0]
    assert "## Not a heading" not in headings

    missing_sections, all_headings = extract_doc_sections(sample, "nonexistent")
    assert missing_sections == []
    assert all_headings == ["# Top Guide", "## Auth", "### Auth Tokens", "## Storage"]

    # Full core doc via standalone console
    code, full_out = await _run_console(["docs:read", "testing.md"], standalone=True)
    assert code == 0, full_out
    assert "TestClient" in full_out

    # Section filtering (case-insensitive) via standalone console
    sec_code, sec_out = await _run_console(
        ["docs:read", "testing.md", "--section", "testclient"], standalone=True
    )
    assert sec_code == 0, sec_out
    assert "TestClient" in sec_out
    assert len(sec_out) < len(full_out)

    # Missing section prints available headings and exits non-zero
    bad_sec_code, bad_sec_out = await _run_console(
        ["docs:read", "testing.md", "--section", "zzzz_no_such_section"], standalone=True
    )
    assert bad_sec_code == 1
    assert "No section matching" in bad_sec_out
    assert "Available headings:" in bad_sec_out

    # Missing doc prints available docs (and close match) and exits non-zero
    missing_code, missing_out = await _run_console(["docs:read", "testing"], standalone=True)
    assert missing_code == 1
    assert "Available docs:" in missing_out
    assert "testing.md" in missing_out

    # Also registered on app Console (default_commands)
    app_code, app_out = await _run_console(
        ["docs:read", "testing.md", "--section", "TestClient"], standalone=False
    )
    assert app_code == 0, app_out
    assert "TestClient" in app_out


@pytest.mark.docs
def test_cli_entrypoint_docs_read() -> None:
    from click.testing import CliRunner

    from karu.cli import main

    runner = CliRunner()
    sec_res = runner.invoke(main, ["docs:read", "testing.md", "--section", "testclient"])
    assert sec_res.exit_code == 0, sec_res.output
    assert "TestClient" in sec_res.output

    missing_res = runner.invoke(main, ["docs:read", "does-not-exist.md"])
    assert missing_res.exit_code == 1
    assert "Available docs:" in missing_res.output
