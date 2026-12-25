"""Unit tests for the PostgreSQL schema isolation helper behind ``postgres_schema()``."""

from __future__ import annotations

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import make_url

from karu.testing.services import with_pg_search_path


def test_with_pg_search_path_preserves_existing_options_with_percent_encoding() -> None:
    base = "postgresql://karu:karu@localhost:5432/karu_test?options=-cstatement_timeout=5000"
    scoped = with_pg_search_path(base, "karu_t_abc123")

    assert "+" not in scoped
    assert "%20" in scoped

    sa_url = make_url(scoped)
    assert sa_url.query["options"] == "-cstatement_timeout=5000 -csearch_path=karu_t_abc123,public"

    pq_params = conninfo_to_dict(scoped)
    assert pq_params["options"] == "-cstatement_timeout=5000 -csearch_path=karu_t_abc123,public"


def test_with_pg_search_path_without_existing_options() -> None:
    base = "postgresql://karu:karu@localhost:5432/karu_test"
    scoped = with_pg_search_path(base, "karu_t_xyz789")

    sa_url = make_url(scoped)
    assert sa_url.query["options"] == "-csearch_path=karu_t_xyz789,public"
    assert conninfo_to_dict(scoped)["options"] == "-csearch_path=karu_t_xyz789,public"
