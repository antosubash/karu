"""Regression tests for OWASP hardening fixes in karu-content."""

from __future__ import annotations

from karu_content.collections import Collection, Field
from karu_content.entry_page import visible_fields


def test_visible_fields_revalidates_url_fields_at_render_time() -> None:
    col = Collection(
        slug="links",
        label="Links",
        fields=(
            Field(name="website", label="Website", kind="url"),
            Field(name="safe_site", label="Safe", kind="url"),
        ),
    )
    rows = visible_fields(
        col,
        {
            "website": "javascript:alert(1)",
            "safe_site": "https://example.com/docs",
        },
        card_only=False,
    )
    by_name = {row["name"]: row["value"] for row in rows}
    assert "website" not in by_name
    assert by_name["safe_site"] == "https://example.com/docs"
