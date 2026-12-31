"""Unit tests for SQL normalization, hashing, and secret scrubbing."""

from __future__ import annotations

from karu_monitor.privacy import (
    family_hash_of,
    is_monitor_sql,
    normalize_sql,
    sanitize_text,
    scrub_content,
    scrub_headers_for_monitor,
)


def test_normalize_sql_collapses_literals_and_in_lists() -> None:
    a = normalize_sql("SELECT * FROM users WHERE id = 42 AND email = 'a@b.com'")
    b = normalize_sql("SELECT  *  FROM users WHERE id = 99 AND email = 'x@y.com'")
    assert a == b
    assert family_hash_of("query", "sqlite", a) == family_hash_of("query", "sqlite", b)

    in_small = normalize_sql("SELECT * FROM posts WHERE id IN (1, 2)")
    in_large = normalize_sql("SELECT * FROM posts WHERE id IN (1, 2, 3, 4, 5)")
    assert in_small == in_large


def test_is_monitor_sql_detects_own_tables() -> None:
    assert is_monitor_sql("INSERT INTO monitor_entries (id) VALUES (:id)")
    assert is_monitor_sql("SELECT * FROM monitor_entry_tags WHERE tag = 'slow'")
    assert not is_monitor_sql("SELECT * FROM users WHERE id = 1")


def test_scrub_headers_and_content_redacts_secrets() -> None:
    headers = scrub_headers_for_monitor(
        {
            "authorization": "Bearer super-secret-jwt",
            "cookie": "karu_session=abc123",
            "x-request-id": "req-1",
            "x-custom-pin": "9999",
        },
        extra_keys=("custom_pin",),
    )
    assert "super-secret-jwt" not in str(headers)
    assert "abc123" not in str(headers)
    assert "9999" not in str(headers)
    assert headers["x-request-id"] == "req-1"

    content = scrub_content(
        {"password": "hunter2", "api_token": "tok_123", "safe": "ok"},
        max_bytes=4096,
    )
    assert "hunter2" not in str(content)
    assert "tok_123" not in str(content)
    assert content["safe"] == "ok"


def test_sanitize_text_strips_nul_and_truncates() -> None:
    cleaned = sanitize_text("hello\x00world", max_bytes=100)
    assert "\x00" not in cleaned
    assert cleaned == "hello?world"

    long_text = sanitize_text("a" * 5000, max_bytes=100)
    assert len(long_text.encode("utf-8")) <= 100
    assert "truncated" in long_text
