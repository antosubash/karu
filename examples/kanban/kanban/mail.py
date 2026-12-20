"""Invite mail + signed invite URLs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from karu import require_app
from karu.mail import Email

INVITE_TTL = timedelta(days=3)


def signed_invite_url(board_id: int, email: str) -> str:
    """Temporary signed URL; the invitee address is part of the signed query string."""
    return require_app("kanban").urls.temporary_signed_route(
        "invites.accept", INVITE_TTL, board_id, email=email
    )


@dataclass(frozen=True, slots=True)
class InviteMail:
    board_name: str
    inviter: str
    email: str
    url: str

    def build(self) -> Email:
        return (
            Email()
            .to(self.email)
            .subject(f"{self.inviter} invited you to “{self.board_name}”")
            .view(
                "emails/invite",
                {"board": self.board_name, "inviter": self.inviter, "url": self.url},
            )
            .text(f"{self.inviter} invited you to {self.board_name}: {self.url}")
        )
