"""Shared pytest hooks for the framework suite."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from karu.testing.services import POSTGRES_URL_ENV, REDIS_URL_ENV, is_connection_refused


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[Any]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Turn 'connection refused' to a live Redis/Postgres into a skip naming the env var.

    A fresh clone without services (or with them on other ports) should look healthy, not broken.
    """
    report = yield
    if report.failed and call.excinfo is not None and is_connection_refused(call.excinfo.value):
        report.outcome = "skipped"
        report.longrepr = (
            str(item.path),
            item.location[1] or 0,
            "Skipped: live service unreachable (connection refused); start Redis/Postgres or set "
            f"{REDIS_URL_ENV} / {POSTGRES_URL_ENV} to reachable instances.",
        )
    return report
