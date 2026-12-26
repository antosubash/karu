"""The mail of an invitation. It goes to someone who may not know the app, so it says little."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from karu import require_app
from karu.i18n import gettext as _
from karu.mail import Address, Email

from karu_teams.settings import current_settings

__all__ = ["LIFETIME_DAYS", "InvitationMail", "checked_invitation_url", "send_invitation"]

LIFETIME_DAYS = 7
"""How long an invitation can be answered."""

_TOKEN = "{token}"  # noqa: S105 - the place of a token, not one
_JOINERS = "\u200c\u200d"  # invisible, but some languages and emoji need them
_LINK_PARTS = re.compile(r"(?<=\S)([.\u3002\uff0e\uff61:/@])(?=\S)")


@dataclass(frozen=True, slots=True)
class InvitationMail:
    """Asks someone to join a team."""

    team: str
    url: str = field(repr=False)
    email: str

    def build(self) -> Email:
        app = require_app("karu_teams")
        name = _plain(self.team)
        values = {
            "app": app.brand.name or app.config.app.name,
            "team": _without_links(name),
            "email": self.email,
            "days": LIFETIME_DAYS,
            "url": self.url,
        }
        lines = (
            _("You are invited to the team “{team}” on {app}.", **values),
            _("Open this address to answer:\n{url}", **values),
            _(
                "The link works for {days} days, and only for an account with the address {email}.",
                **values,
            ),
            _("If you didn't expect this, ignore this mail."),
        )
        return (
            Email()
            .subject(_("{app}: invitation to the team “{team}”", app=values["app"], team=name))
            .text("\n\n".join(lines))
            .view("teams::mail/invitation", values)
        )


def send_invitation(team: str, email: str, token: str) -> None:
    """Mail the link after the transaction, without letting the one who invites wait for it.

    If that fails, the app logs the error, and the invitation can be sent again.
    """
    app = require_app("karu_teams")
    url = app.urls.to(current_settings().invitation_url.replace(_TOKEN, token))
    mail = InvitationMail(team, url, email)

    async def send() -> None:
        await app.mail.to(Address(email)).queue(mail)

    app.background(send)


def checked_invitation_url(url: str) -> str:
    """Return the address of the page for invitations, or raise if a token can't go into it."""
    if not re.match(r"/(?!/)|https?://[^/?#]", url):
        raise ValueError(
            f"TeamsPackage(invitation_url={url!r}) must begin with '/' or with 'https://'."
        )
    path, *rest = re.split(r"[?#]", url, maxsplit=1)
    if _TOKEN in path or not rest or rest[0].count(_TOKEN) != 1:
        raise ValueError(
            f"TeamsPackage(invitation_url={url!r}) needs {_TOKEN} once and after a '?', as in "
            f"'/join?token={_TOKEN}'. In the path, the logs of the app would keep it."
        )
    return url


def _plain(name: str) -> str:
    """Return the name of a team without characters that hide or turn around the text."""
    return "".join(char for char in name if char.isprintable() or char in _JOINERS)


def _without_links(name: str) -> str:
    """Return a name in which mail apps find no address to make a link of.

    An invisible space after each dot looks the same to people. The name is what someone typed, and
    the only link in the mail must be that of the app.
    """
    return _LINK_PARTS.sub("\\1\u200b", name)
