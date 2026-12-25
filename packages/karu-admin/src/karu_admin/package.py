"""What the package adds to an app."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from karu import Registrar, require_app
from karu.auth import Ability, Decision
from karu.session import StartSession

from karu_admin.access import is_member
from karu_admin.commands import GrantCommand, MembersCommand, RevokeCommand
from karu_admin.migrations import MIGRATIONS
from karu_admin.routes import routes_at
from karu_admin.settings import Settings

_HERE = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class AdminPackage:
    """Add with ``Options(packages=(AdminPackage(),))``. The app needs ``Options(users=...)``."""

    path: str = "/admin"
    """The address of the panel."""

    can_enter: Callable[[Any], bool | Decision | Awaitable[bool | Decision]] = is_member
    """Who may use the panel, given the signed-in user. By default whom ``admin:grant`` let in."""

    session: StartSession = field(default_factory=StartSession)
    """The same as in the app's own middleware, if that gives ``StartSession`` a store."""

    def register(self, r: Registrar) -> None:
        can_enter = self.can_enter
        if not isinstance(can_enter, Ability):
            can_enter = Ability(can_enter)
        r.services(Settings(can_enter=can_enter))
        r.migrations(*MIGRATIONS)
        r.commands(GrantCommand(), RevokeCommand(), MembersCommand())
        r.views("admin", _HERE / "views")
        r.vendor_assets("admin", _HERE / "assets")
        r.translations(_HERE / "locales")
        r.bare(routes_at(self.path, self.session))
        r.on_startup(_check_users)


def _check_users() -> None:
    if require_app("karu_admin").users is None:
        raise ValueError(
            "AdminPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )
