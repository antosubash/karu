"""Unit tests for the PostgreSQL schema isolation fixture helper in tests/conftest.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import make_url


def _load_conftest() -> Any:
    conftest_path = Path(__file__).resolve().parents[1] / "conftest.py"
    spec = importlib.util.spec_from_file_location("karu_tests_conftest", conftest_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_with_pg_search_path_preserves_existing_options_with_percent_encoding() -> None:
    with_pg_search_path = _load_conftest().with_pg_search_path
    base = "postgresql://karu:karu@localhost:5432/karu_test?options=-cstatement_timeout=5000"
    scoped = with_pg_search_path(base, "karu_t_abc123")

    assert "+" not in scoped
    assert "%20" in scoped

    sa_url = make_url(scoped)
    assert sa_url.query["options"] == "-cstatement_timeout=5000 -csearch_path=karu_t_abc123,public"

    pq_params = conninfo_to_dict(scoped)
    assert pq_params["options"] == "-cstatement_timeout=5000 -csearch_path=karu_t_abc123,public"


def test_with_pg_search_path_without_existing_options() -> None:
    with_pg_search_path = _load_conftest().with_pg_search_path
    base = "postgresql://karu:karu@localhost:5432/karu_test"
    scoped = with_pg_search_path(base, "karu_t_xyz789")

    sa_url = make_url(scoped)
    assert sa_url.query["options"] == "-csearch_path=karu_t_xyz789,public"
    assert conninfo_to_dict(scoped)["options"] == "-csearch_path=karu_t_xyz789,public"
