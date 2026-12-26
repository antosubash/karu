"""Signing out to answer an invitation with another account."""

from __future__ import annotations

from karu.web import Request, Response

from karu_teams.pages.joins import back_to, token_of


async def destroy(request: Request) -> Response:
    """Sign out here only, and go back to the invitation, which asks for a login."""
    token = await token_of(request)
    await request.app.session_guard.logout_current_device(request)
    return back_to(request, token)
