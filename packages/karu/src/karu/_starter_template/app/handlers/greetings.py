"""The greetings resource: a sample CSRF-protected form post."""

from __future__ import annotations

from karu import inertia
from karu.web import Request, Response, redirect


async def store(request: Request) -> Response:
    """Flash a message and redirect back to the welcome page (303)."""
    inertia.flash("status", "Hello from Karu!", request=request)
    return redirect("/", status=303)
