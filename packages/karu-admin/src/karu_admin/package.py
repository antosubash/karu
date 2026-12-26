"""What the package adds to an app."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from karu import Registrar, require_app
from karu.auth import ModelUsers
from karu.brand import Brand, ThemeStylesheet
from karu.schedule import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
)
from karu.session import StartSession

from karu_admin.access import is_member
from karu_admin.accounts import id_field
from karu_admin.commands import (
    CheckCommand,
    GrantCommand,
    MembersCommand,
    PruneHistoryCommand,
    RevokeCommand,
    SetupCommand,
)
from karu_admin.extensions import AdminPages, checked_pages, names_from
from karu_admin.migrations import MIGRATIONS
from karu_admin.resources import Resource, Section, sections_of
from karu_admin.routes import routes_at
from karu_admin.rules import Rule, ability, no_one
from karu_admin.settings import Settings
from karu_admin.task_runs import on_failed, on_finished, on_skipped, on_starting

_HERE = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class AdminPackage:
    """Add with ``Options(packages=(AdminPackage(),))``. The app needs ``Options(users=...)``."""

    resources: Sequence[Resource[Any]] = ()
    """The models that the panel shows. It shows none that isn't listed here."""

    path: str = "/admin"
    """The address of the panel."""

    can_enter: Rule = is_member
    """Who may use the panel, given the signed-in user. By default whom ``admin:grant`` let in."""

    can_operate: Rule = no_one
    """Who may see and change what runs, such as failed jobs and flags. By default nobody."""

    session: StartSession = field(default_factory=StartSession)
    """The same as in the app's own middleware, if that gives ``StartSession`` a store."""

    brand: Brand | None = None
    """Optional brand overriding ``Options(brand=...)`` for the panel alone."""

    pages: Sequence[AdminPages] = ()
    """Pages of other packages, and of the app, in the panel."""

    def register(self, r: Registrar) -> None:
        base = "/" + self.path.strip("/") if self.path.strip("/") else ""
        stylesheet = (
            ThemeStylesheet.from_tokens(self.brand.tokens, path=f"{base}/_theme.css")
            if self.brand is not None
            else None
        )
        can_operate = ability(self.can_operate)
        pages = checked_pages(self.pages, can_operate)
        settings = Settings(
            can_enter=ability(self.can_enter),
            can_operate=can_operate,
            sections=sections_of(self.resources, names_from(self.pages, pages)),
            pages=pages,
            brand=self.brand,
            stylesheet=stylesheet,
            uses_default_access=self.can_enter is is_member,
        )
        r.services(settings)
        r.migrations(*MIGRATIONS)
        r.commands(
            CheckCommand(),
            GrantCommand(),
            RevokeCommand(),
            MembersCommand(),
            PruneHistoryCommand(),
            SetupCommand(),
        )
        r.views("admin", _HERE / "views")
        r.vendor_assets("admin", _HERE / "assets")
        r.translations(_HERE / "locales")
        r.bare(routes_at(self.path, self.session, stylesheet=stylesheet, pages=tuple(self.pages)))
        r.listen(ScheduledTaskStarting, on_starting)
        r.listen(ScheduledTaskFinished, on_finished)
        r.listen(ScheduledTaskFailed, on_failed)
        r.listen(ScheduledTaskSkipped, on_skipped)
        r.on_startup(partial(_check_users, tuple(settings.sections.values())))


def _check_users(sections: tuple[Section, ...]) -> None:
    users = require_app("karu_admin").users
    if users is None:
        raise ValueError(
            "AdminPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )
    if isinstance(users, ModelUsers):
        for section in sections:
            if section.create_form or section.edit_form or section.deletes:
                id_field(section.model, users.model)  # which refuses what it couldn't guard
