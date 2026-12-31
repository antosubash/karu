"""Built-in ``verify`` console command."""

from __future__ import annotations

from pathlib import Path

import click

from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu.console.command import ConsoleContext

__all__ = ["VerifyCommand"]


class VerifyCommand:
    """Verify routes, migrations, structure, links, auth, CSRF, and edge-case boundaries."""

    name = "verify"
    with_startup_hooks = False
    description = "Verify app wiring, auth/CSRF guards, links, and edge-case boundaries."
    params = (
        click.Option(["--manifest"], is_flag=True, help="Print the app capability manifest."),
        click.Option(["--json"], is_flag=True, help="Print machine-readable JSON output."),
        click.Option(
            ["--browser"],
            is_flag=True,
            help="Run headless Playwright checks and capture desktop/mobile screenshots.",
        ),
        click.Option(
            ["--report"],
            type=str,
            default=None,
            help="Write a self-contained HTML report to this path "
            "(defaults to storage/verify/index.html when --browser is used).",
        ),
        click.Option(
            ["--no-report"],
            is_flag=True,
            help="Do not write an HTML report even when --browser is used.",
        ),
        click.Option(
            ["--no-structure"],
            is_flag=True,
            help="Skip the app module structure contract check.",
        ),
        click.Option(["--strict"], is_flag=True, help="Fail with exit code 1 on warnings too."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu.verify.runner import verify_app

        c.require_app()
        check_structure = False if c.params["no_structure"] else None
        use_browser = bool(c.params["browser"])
        report_opt: str | None = c.params["report"]
        report_path: Path | None = None
        if not c.params["no_report"]:
            if report_opt:
                report_path = Path(report_opt)
            elif use_browser:
                report_path = resolve_app_root(c.app) / "storage" / "verify" / "index.html"

        report = await verify_app(
            c.app.options,
            check_structure=check_structure,
            browser=use_browser,
            report_path=report_path,
        )
        if c.params["json"]:
            c.echo_raw(encode_json_str(report.to_dict()))
        else:
            c.echo_raw(report.format_summary(include_manifest=bool(c.params["manifest"])))
        return 0 if report.passed(strict=bool(c.params["strict"])) else 1
