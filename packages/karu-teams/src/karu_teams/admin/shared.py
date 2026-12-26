"""What several of the pages need."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated, Any

from karu.i18n import gettext as _
from karu.web import NotFoundError, Request, Response, redirect
from pydantic import BaseModel, StringConstraints

from karu_teams.accounts import AccountError, account_of, is_unproven, user_with_address
from karu_teams.current import find_team
from karu_teams.forms import (
    PER_PAGE,
    AccountForm,
    checked_role,
    choices_of,
    label_of,
    page_number,
    refused,
    team_role_choices,
    without_nul,
)
from karu_teams.models import Team
from karu_teams.roles import MAX_NAME

__all__ = [
    "PER_PAGE",
    "ROLES_PAGES",
    "TEAMS_PAGES",
    "AccountForm",
    "GiveForm",
    "answer_404_if_gone",
    "checked_role",
    "choices_of",
    "find_account",
    "label_of",
    "page_number",
    "refuse_if_gone",
    "refused",
    "team_of",
    "team_role_choices",
    "to",
    "without_nul",
]

TEAMS_PAGES = "teams"
ROLES_PAGES = "teams-roles"

type _Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class GiveForm(BaseModel):
    """The address of an account, and the role that it should get."""

    email: _Text
    role: Annotated[str, StringConstraints(max_length=MAX_NAME)]
    confirmed: str = ""
    """The address that someone confirmed although nobody proved that it is theirs."""


async def find_account(form: GiveForm) -> Any:  # noqa: ANN401 - a user of the app
    """Return the user with this address, or say in the form why they can't get anything."""
    user = await user_with_address(without_nul(form.email))
    if user is None:
        raise refused(form, "email", _("No user has this email address."))
    account = await account_of(user)
    if account is not None and not account.is_dated:
        raise refused(
            form,
            "email",
            _("This account has nothing in created_at. Fill it first, or it can't have a role."),
        )
    if is_unproven(user) and form.confirmed != form.email:
        raise refused(
            form,
            "confirmed",
            _("This account never proved that the address is theirs. It may be someone else's."),
        )
    return user


async def team_of(request: Request) -> Team:
    """Return the team in the address, or answer with a 404."""
    team = await find_team(Team.slug == without_nul(request.path_value("team")))
    if team is None:
        raise NotFoundError()
    return team


@contextmanager
def refuse_if_gone(form: GiveForm) -> Generator[None]:
    """Say in the form if the account was deleted while the request ran."""
    try:
        yield
    except AccountError as exc:
        raise refused(form, "email", _("No user has this email address.")) from exc


@contextmanager
def answer_404_if_gone() -> Generator[None]:
    """Answer with a 404 if a team or its member was removed while the request ran."""
    try:
        yield
    except LookupError as exc:
        if type(exc) is not LookupError:  # such as a KeyError, which is a bug
            raise
        raise NotFoundError() from exc


def to(request: Request, route: str, *params: object, **query: object) -> Response:
    """Send the browser to ``admin.<route>`` after a form."""
    return redirect(request.app.urls.route_path(f"admin.{route}", *params, **query), status=303)
