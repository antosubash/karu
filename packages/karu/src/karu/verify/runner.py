"""Runner orchestrating isolated migrations, structural contracts, probes, and scenarios."""

from __future__ import annotations

import dataclasses
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from karu._internal.fs import resolve_app_root
from karu.config.env import _DEFAULT_TESTING_ENV
from karu.verify.probes import run_probes
from karu.verify.static import audit_routes, check_route_references, collect_route_infos
from karu.verify.types import Finding, VerifyConfig, VerifyReport

if TYPE_CHECKING:
    from karu.app import App
    from karu.options import Options

__all__ = ["assert_verified", "verify_app"]


async def _list_tables(app: App) -> list[str]:
    try:
        from karu.schema import Schema
    except ImportError:
        return []
    try:
        return await Schema(app.db).tables()
    except Exception:
        return []


def _apply_exemptions(report: VerifyReport, exempt_checks: tuple[tuple[str, str], ...]) -> None:
    """Filter exempted findings and warn on any exemption that matched nothing."""
    if not exempt_checks:
        return
    matched: dict[tuple[str, str], bool] = dict.fromkeys(exempt_checks, False)
    kept: list[Finding] = []
    for finding in report.findings:
        key = (finding.category, finding.target)
        if key in matched:
            matched[key] = True
            continue
        kept.append(finding)
    for (category, target), used in matched.items():
        if not used:
            kept.append(
                Finding(
                    "warn",
                    "stale-exemption",
                    f"{category}:{target}",
                    f"Remove ({category!r}, {target!r}) from VerifyConfig.exempt_checks; "
                    "it matched no finding.",
                )
            )
    report.findings = kept


async def verify_app(
    options: Options,
    *,
    config: VerifyConfig | None = None,
    check_structure: bool | None = None,
    app_root: Path | None = None,
    browser: bool = False,
    report_path: str | Path | None = None,
) -> VerifyReport:
    """Verify a Karu application in an isolated temporary database and return a ``VerifyReport``."""
    from karu.testing import TestClient

    t0 = time.perf_counter()
    cfg = config if config is not None else (options.verify or VerifyConfig())
    run_structure = cfg.check_structure if check_structure is None else check_structure
    report = VerifyReport()

    replace_kwargs: dict[str, object] = {"db": None}
    if app_root is not None:
        replace_kwargs["base_path"] = app_root
    isolated_opts = dataclasses.replace(options, **replace_kwargs)  # type: ignore[arg-type]

    app_name = "Karu App"
    with tempfile.TemporaryDirectory(prefix="karu_verify_") as tmp:
        db_path = Path(tmp) / "verify.sqlite"
        verify_env = {
            **_DEFAULT_TESTING_ENV,
            "DB_URL": f"sqlite+aiosqlite:///{db_path}",
            "DB_READ_URLS": "",
            "CACHE_DRIVER": "memory",
            "SESSION_DRIVER": "memory",
            "QUEUE_DRIVER": "sync",
            "MAIL_MAILER": "log",
            "SETTINGS_STORE": "memory",
            "WORKFLOW_STORE": "memory",
            "AI_CONVERSATION_STORE": "memory",
        }
        async with TestClient(isolated_opts, env=verify_env) as client:
            app: App = client.app
            app_name = app.config.app.name or "Karu App"

            # 1. Fresh DB migrations
            report.checks_run += 1
            if app.migrations:
                res = await client.command().run("migrate")
                if res.exit_code != 0:
                    report.add("error", "migrations", "db", f"Migration failed: {res.output}")
                    report.duration_ms = (time.perf_counter() - t0) * 1000
                    if report_path is not None:
                        from karu.verify.report_html import write_html_report

                        written = write_html_report(report, Path(report_path), app_name=app_name)
                        report.report_path = str(written)
                    return report
                report.tables = await _list_tables(app)

            # 2. Structural contract
            root = app_root if app_root is not None else resolve_app_root(app)
            if run_structure and (root / "app").is_dir():
                report.checks_run += 1
                try:
                    from karu.testing.contracts.app_structure import contract_app_structure
                except ImportError:
                    pass
                else:
                    try:
                        contract_app_structure(app, exempt=cfg.exempt_structure)
                    except AssertionError as exc:
                        report.add("error", "structure", "app/", str(exc))

            # 3. Route table & capability manifest metadata
            routes = collect_route_infos(app)
            report.routes = [r.to_summary() for r in routes]
            report.packages = [type(p).__name__ for p in options.packages]
            raw_jobs = getattr(app, "_jobs", ())
            report.jobs = sorted(
                raw_jobs.keys()
                if isinstance(raw_jobs, dict)
                else (getattr(j, "__name__", str(j)) for j in raw_jobs)
            )
            report.commands = sorted(getattr(cmd, "name", str(cmd)) for cmd in app.commands)

            # 4. Static checks (route() refs & route middleware hygiene)
            check_route_references(app, root, report)
            audit_routes(routes, report)

            # 5. Live ASGI probes (guest, verified, unverified)
            html_paths = await run_probes(client, routes, report, skip_uris=cfg.skip_uris)

            # 6. Registered package & app verification scenarios (packages first, app last)
            for scenario in (*app.verify_scenarios, *cfg.scenarios):
                report.checks_run += 1
                try:
                    await scenario.run(client, report)
                except Exception as exc:
                    report.add(
                        "error",
                        "scenario",
                        scenario.name,
                        f"Scenario raised {type(exc).__name__}: {exc}",
                    )

            # 7. Optional Playwright browser checks & visual snapshots
            if browser:
                from karu.verify.browser import run_browser_checks

                await run_browser_checks(app, [*html_paths, *report.browser_paths], report)

    _apply_exemptions(report, cfg.exempt_checks)
    report.duration_ms = (time.perf_counter() - t0) * 1000
    if report_path is not None:
        from karu.verify.report_html import write_html_report

        written = write_html_report(report, Path(report_path), app_name=app_name)
        report.report_path = str(written)
    return report


async def assert_verified(
    options: Options,
    *,
    config: VerifyConfig | None = None,
    check_structure: bool | None = None,
    app_root: Path | None = None,
    browser: bool = False,
    report_path: str | Path | None = None,
    strict: bool = False,
) -> VerifyReport:
    """Run ``verify_app()`` and raise ``AssertionError`` if any check fails."""
    report = await verify_app(
        options,
        config=config,
        check_structure=check_structure,
        app_root=app_root,
        browser=browser,
        report_path=report_path,
    )
    if not report.passed(strict=strict):
        raise AssertionError(report.format_summary())
    return report
