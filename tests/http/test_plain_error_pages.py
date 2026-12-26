"""What a visitor reads on Karu's own error pages."""

from __future__ import annotations

import pytest

from karu import errors
from karu.web._error_views import server_error_message, visitor_message


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (errors.NotFoundError(), "Page not found."),
        (errors.InvalidSignatureError(), "This link is invalid or has expired."),
        (errors.ExpiredSignatureError(), "This link is invalid or has expired."),
        (errors.InvalidSignatureError("Ask for a new invitation."), "Ask for a new invitation."),
    ],
)
def test_an_error_page_says_what_happened_in_plain_words(
    error: errors.HttpError, shown: str
) -> None:
    assert visitor_message(error) == shown


def test_a_server_error_says_that_the_visitor_can_try_again() -> None:
    assert "try again" in server_error_message()
