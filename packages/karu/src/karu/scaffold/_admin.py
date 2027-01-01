"""Adds the admin panel of ``karu new --admin`` to an app that was just written.

The panel is the ``karu-contrib[admin]`` package, which brings its own pages, sign-in and tables.
An app only needs users for it, so an app without a login gets the ``User`` model of the React app.
"""

from __future__ import annotations

from pathlib import Path

from karu.scaffold._edits import Edit, apply_edits

__all__ = ["USER_FILES_FROM_REACT", "add_admin", "readme_admin"]

# What the React app has anyway, and the others need when they have no login.
USER_FILES_FROM_REACT = (
    "app/models",
    "app/database/migrations/m20260101000000_create_users.py",
    "app/database/factories/user_factory.py",
)

_BOOTSTRAP = "app/bootstrap.py"
_MIGRATIONS = "app/database/migrations/__init__.py"
_USERS_IMPORT = (
    "from app.database.migrations.m20260101000000_create_users import MIGRATION as CREATE_USERS\n"
)

_PANEL = '''def _admin_panel() -> AdminPackage:
    """The panel at /admin, for the people let in with ``admin:grant``."""
    # List here the models that admins may see. The pages about the running app (failed jobs,
    # the schedule, the cache) stay closed until you give can_operate= a rule.
    return AdminPackage(resources=(Resource(User, columns=(User.name, User.email)),))


def create_options('''

_EDITS = (
    Edit(
        _BOOTSTRAP,
        "\n\nfrom app.commands import",
        "\nfrom karu_contrib.admin import AdminPackage, Resource\n\nfrom app.commands import",
    ),
    Edit(_BOOTSTRAP, "def create_options(", _PANEL),
    Edit(
        _BOOTSTRAP, "        env=env,\n", "        env=env,\n        packages=(_admin_panel(),),\n"
    ),
    Edit(
        "app/commands/schedule.py",
        "    del schedule\n",
        "    # The admin panel's history grows until something deletes its old entries.\n"
        '    schedule.command("admin:prune-history", "--days=365").daily()\n',
    ),
)

_TEST = '''"""Feature tests for the admin panel that ``app/bootstrap.py`` turns on."""

from __future__ import annotations

from karu.dates import now
from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory


async def test_only_the_people_who_were_let_in_reach_the_panel(client: TestClient) -> None:
    async with client.refresh_database():
        member = await UserFactory().create(email="ada@example.com", email_verified_at=now())
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()

        client.acting_as(await UserFactory().create())
        (await client.get("/admin")).assert_forbidden()
        client.acting_as(member)
        (await client.get("/admin/data/users")).assert_ok().assert_see("ada@example.com")


async def test_sends_a_guest_to_the_panel_sign_in(client: TestClient) -> None:
    async with client.refresh_database():
        answer = await client.get("/admin", headers={"Accept": "text/html"})
        answer.assert_redirect("/admin/login")
'''


def _user_edits(*, api: bool) -> tuple[Edit, ...]:
    """Tell an app without a login about its users."""
    routes = "api, channels" if api else "channels, web"
    # An API app already lists the migration of its tokens; a Jinja2 app lists none.
    if api:
        tokens = "    MIGRATION as CREATE_API_TOKENS,\n)\n"
        listed = (
            Edit(_MIGRATIONS, tokens, tokens + _USERS_IMPORT),
            Edit(_MIGRATIONS, "(CREATE_API_TOKENS,)", "(CREATE_API_TOKENS, CREATE_USERS)"),
        )
    else:
        imported = "from karu.migrate import Migration\n"
        listed = (
            Edit(_MIGRATIONS, imported, f"{imported}\n{_USERS_IMPORT}"),
            Edit(_MIGRATIONS, "= ()", "= (CREATE_USERS,)"),
        )
    return (
        *listed,
        Edit(
            _BOOTSTRAP,
            "from karu.config import",
            "from karu.auth import ModelUsers\nfrom karu.config import",
        ),
        Edit(
            _BOOTSTRAP,
            f"from app.routes import {routes}\n",
            f"from app.models import User\nfrom app.routes import {routes}\n",
        ),
        Edit(
            _BOOTSTRAP,
            "        jobs=JOBS,\n",
            "        jobs=JOBS,\n"
            '        users=ModelUsers(User, remember_token_col="remember_token_hash"),'
            "  # noqa: S106\n",
        ),
    )


def add_admin(target: Path, *, has_users: bool, api: bool) -> None:
    """Turn the panel on in the app at ``target``, and write its test."""
    apply_edits(target, _EDITS if has_users else _EDITS + _user_edits(api=api))
    test = target / "tests" / "feature" / "test_admin.py"
    test.write_text(_TEST, encoding="utf-8")


def readme_admin() -> str:
    """The README section about the panel."""
    return (
        "\n## Admin panel\n\n"
        "Nobody can use it until you let them in:\n\n"
        "```bash\n"
        "uv run python main.py migrate\n"
        "uv run python main.py admin:grant you@example.com\n"
        "```\n\n"
        "With no account for that address, the command asks for a name and a password and "
        "creates one.\nThen open `/admin`. List your models in `_admin_panel()` in "
        "`app/bootstrap.py`; the guide of\n"
        "[karu-contrib[admin]](https://github.com/antosubash/karu-contrib/blob/main/docs/admin.md)"
        " says what it can do.\n"
    )
