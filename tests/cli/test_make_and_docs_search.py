"""Tests for new make:* CLI generators and docs:search command/helper."""

from __future__ import annotations

import ast
import io
from pathlib import Path
from typing import Any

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

    # Generated policy exposes real Ability instances compatible with karu.auth.check_ability
    from types import SimpleNamespace

    from karu.auth import Ability, check_ability

    policy_ns: dict[str, object] = {}
    exec(  # noqa: S102
        compile(
            (tmp_path / "app/policies/post_policy.py").read_text(encoding="utf-8"),
            "post_policy.py",
            "exec",
        ),
        policy_ns,
    )
    policy_cls: Any = policy_ns["PostPolicy"]
    assert isinstance(policy_cls.view, Ability)
    assert isinstance(policy_cls.update, Ability)
    owner = SimpleNamespace(id=1)
    other = SimpleNamespace(id=2)
    post = SimpleNamespace(user_id=1)
    assert (await check_ability(policy_cls.update, post, user=owner)).allowed is True
    assert (await check_ability(policy_cls.update, post, user=other)).allowed is False
    assert (await check_ability(policy_cls.view, post, user=other)).allowed is False


async def test_docs_search_helper_and_cli_command() -> None:
    # Preserve the 10-bundled-doc invariant
    assert len(list_docs()) == 11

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

    flag_code, flag_output = await _run_console(
        ["docs:search", "--", "--karu-source"], standalone=True
    )
    assert flag_code == 0, flag_output
    assert "--karu-source" in flag_output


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
    assert empty_res.exit_code == 1
    assert "Usage:" in empty_res.output

    bad_res = runner.invoke(main, ["docs:search", "workflow", "--limit=0"])
    assert bad_res.exit_code == 1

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


def test_console_args_helpers_honor_end_of_options_separator() -> None:
    from karu.console._args import flag_value, has_flag, positional_args

    assert has_flag(["--", "--force"], "--force") is False
    assert has_flag(["--force", "--"], "--force") is True
    assert flag_value(["--", "--limit=5"], "--limit") is None
    assert flag_value(["--limit=5", "--", "--limit=0"], "--limit") == "5"
    assert positional_args(
        ["--limit", "3", "--", "--force", "--limit=0"], value_flags=("--limit",)
    ) == [
        "--force",
        "--limit=0",
    ]
