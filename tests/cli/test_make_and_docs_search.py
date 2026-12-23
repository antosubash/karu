"""Tests for new make:* CLI generators and docs:search command/helper."""

from __future__ import annotations

import ast
import io
from pathlib import Path

from rich.console import Console as RichConsole

from karu.console.builtin import default_commands, standalone_commands
from karu.console.runner import Console
from karu.docs import list_docs, search_docs


async def _run_console(args: list[str], *, standalone: bool = False) -> tuple[int, str]:
    buf = io.StringIO()
    rich_con = RichConsole(file=buf, force_terminal=False, no_color=True, width=160)
    cmds = standalone_commands() if standalone else default_commands()
    runner = Console(console=rich_con, defaults=cmds)
    code = await runner.arun(args, enter_app=False)
    return code, buf.getvalue()


async def test_make_notification_workflow_mail_policy_generate_valid_python(
    tmp_path: Path,
) -> None:
    cases = (
        ("make:notification", "InvoicePaid", "app/notifications/invoice_paid.py", "Notification"),
        ("make:workflow", "OrderFulfillment", "app/workflows/order_fulfillment.py", "Workflow"),
        ("make:mail", "WelcomeEmail", "app/mail/welcome_email.py", "Email"),
        ("make:policy", "PostPolicy", "app/policies/post_policy.py", "Decision"),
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


async def test_docs_search_helper_and_cli_command() -> None:
    # Preserve the 10-bundled-doc invariant
    assert len(list_docs()) == 10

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
    assert code_empty == 1
    assert "Usage:" in output_empty

    code_none, output_none = await _run_console(
        ["docs:search", "zzzz_nonexistent_karu_token_9999"], standalone=True
    )
    assert code_none == 0
    assert "No documentation matches" in output_none

    for bad_limit in ("--limit=0", "--limit=-1", "--limit=abc"):
        bad_code, _ = await _run_console(["docs:search", "UnitScope", bad_limit], standalone=True)
        assert bad_code == 1
