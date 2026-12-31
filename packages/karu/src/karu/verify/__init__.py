"""Framework-level application verification: wiring, probes, scenarios, and manifest."""

from __future__ import annotations

from karu.verify.command import VerifyCommand
from karu.verify.report_html import render_html_report, write_html_report
from karu.verify.runner import assert_verified, verify_app
from karu.verify.types import (
    Finding,
    PageSnapshot,
    RouteSummary,
    Severity,
    VerifyConfig,
    VerifyReport,
    VerifyScenario,
)

__all__ = [
    "Finding",
    "PageSnapshot",
    "RouteSummary",
    "Severity",
    "VerifyCommand",
    "VerifyConfig",
    "VerifyReport",
    "VerifyScenario",
    "assert_verified",
    "render_html_report",
    "verify_app",
    "write_html_report",
]
