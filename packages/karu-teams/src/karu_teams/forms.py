"""What the pages for members and those in the admin panel both need for their forms."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated

from karu.i18n import gettext as _
from karu.validation import ValidationError
from karu.web import Request
from pydantic import BaseModel, StringConstraints

from karu_teams.accounts import Account
from karu_teams.names import MAX_TEAM_NAME
from karu_teams.roles import MANAGE_MEMBERS, OWNER, Role

__all__ = [
    "PER_PAGE",
    "AccountForm",
    "TeamForm",
    "checked_role",
    "choices_of",
    "label_of",
    "page_number",
    "refused",
    "team_role_choices",
    "without_nul",
]

PER_PAGE = 25
_LAST_PAGE = 10_000


class AccountForm(BaseModel):
    """The account that a page showed, which a form is about.

    The id alone isn't enough: SQLite can give that of a deleted account to the next one, between
    the page and the click.
    """

    user: str
    """The id of the user."""

    since: str = ""
    """When the account was made, as it is stored beside the id, or nothing."""

    def is_about(self, stored: Account) -> bool:
        return self.since == (stored.created_at or "")


class TeamForm(BaseModel):
    """The name of a team."""

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEAM_NAME)
    ]


def checked_role(form: BaseModel, name: str, roles: Iterable[str]) -> str:
    """Return the name of a role that was chosen, or say in the form that there is no such role."""
    if name not in roles:
        raise refused(form, "role", _("Choose a role from the list."))
    return name


def refused(form: BaseModel, field: str, problem: str) -> ValidationError:
    """Return the error that shows the form again with a problem at one of its fields."""
    return ValidationError({field: [problem]}, old_input=form.model_dump())


def label_of(role: Role | None, name: str) -> str:
    """Return what people read for a role: its label or, if the app dropped it, its name."""
    if role is None:
        return _("{role} (the app has no such role)", role=name)
    return role.name if role.label is None else _(role.label)


def choices_of(roles: Iterable[Role]) -> list[dict[str, str]]:
    """Return the roles for a ``<select>``, each with what the app says about it, if it does."""
    return [
        {"name": role.name, "label": label_of(role, role.name), "about": _description(role)}
        for role in roles
    ]


def team_role_choices(roles: Iterable[Role]) -> list[dict[str, str]]:
    """Return the roles inside a team for a ``<select>``, each with what it lets people do."""
    roles = tuple(roles)
    pairs = zip(roles, choices_of(roles), strict=True)
    # The app's words come last: they need not end like a sentence.
    return [
        {**choice, "about": f"{_about(role)} {choice['about']}".strip()} for role, choice in pairs
    ]


def _description(role: Role) -> str:
    """Return the app's description, translated as its label is, or nothing."""
    # An empty msgid stands for the header of a catalog, so it is never translated.
    return _(role.description) if role.description else ""


def _about(role: Role) -> str:
    """Say in words what the package knows about a role: nothing of the app's own permissions."""
    if role is OWNER:
        return _("Everything, also rename and delete the team.")
    if role.allows(MANAGE_MEMBERS):
        return _(
            "Can invite people, and change or remove members who may do no more than this role."
        )
    return _("Can't invite, change or remove members.")


def page_number(request: Request) -> int:
    return min(max(request.query_int("page", 1), 1), _LAST_PAGE)


def without_nul(text: str) -> str:
    """PostgreSQL refuses this character, so nothing that is stored has it."""
    return text.replace("\x00", "")
