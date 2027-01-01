"""Adds the teams of ``karu new --teams`` to an app that has the login of ``--auth``.

Teams, invitations and roles are the ``karu-contrib[teams]`` package, which brings its own pages,
mail and tables. An app only defines the roles, turns the package on and links to its pages.
"""

from __future__ import annotations

from pathlib import Path

from karu.scaffold._edits import Edit, apply_edits

__all__ = ["add_teams", "readme_teams"]

_BOOTSTRAP = "app/bootstrap.py"

_ROLES = '''"""Who may do what. Roles and permissions are code, so that a review sees them change.

Ask with ``can(permission)`` for the whole app, and ``team_can(permission)`` for the current team.
"""

from __future__ import annotations

from karu_contrib.teams import Role

# Permissions.
OPERATE_APP = "app:operate"
MANAGE_MEMBERS = "members:manage"  # karu-contrib[teams] checks this for inviting and removing

# Roles in the whole app. Give one with: python main.py teams:grant <email> <role>
OPERATOR = "operator"
APP_ROLES = (Role(OPERATOR, OPERATE_APP, label="Operator"),)

# Roles inside a team. Every team also has an "owner", who may do everything in it.
TEAM_ADMIN = "admin"
TEAM_MEMBER = "member"
TEAM_ROLES = (
    Role(TEAM_ADMIN, MANAGE_MEMBERS, label="Admin"),
    Role(TEAM_MEMBER, label="Member"),
)
'''

_TEST = '''"""Feature tests for the teams that ``app/bootstrap.py`` turns on."""

from __future__ import annotations

import re

from karu.testing import TestClient
%IMPORTS%
from app.database.factories.user_factory import UserFactory
from app.roles import %ROLES%


async def test_a_user_makes_a_team_and_invites_another(client: TestClient) -> None:
    async with client.refresh_database():
        owner = await UserFactory().create()
        guest = await UserFactory().create(email="sam@example.com")

        with client.as_browser(), client.without_csrf(), client.fake_mail() as mail:
            with client.acting_as(owner):
                (await client.post("/teams/new", data={"name": "Acme"})).assert_redirect()
                [made] = await teams_of(owner)
                invitations = f"/teams/{made.team.slug}/invitations/new"
                invited = {"email": guest.email, "role": TEAM_MEMBER}
                (await client.post(invitations, data=invited)).assert_redirect()

            [message] = mail.queued_messages()
            link = re.search(r"/join\\?token=([\\w-]+)", message.text or "")
            assert link is not None
            with client.acting_as(guest):
                (await client.get(link[0])).assert_ok().assert_see("Acme")
                (await client.post("/join", data={"token": link[1]})).assert_redirect()

        role = await team_role(made.team, guest)
        assert role is not None and role.name == TEAM_MEMBER
        with client.as_browser(), client.acting_as(owner):
            (await client.get("/dashboard")).assert_ok().assert_see("Acme")
'''

_PANEL_TEST = """

async def test_only_operators_see_the_teams_in_the_panel(client: TestClient) -> None:
    async with client.refresh_database():
        user = await UserFactory().create(email="ada@example.com")
        (await client.command().run("admin:grant", "ada@example.com")).assert_success()

        client.acting_as(user)
        (await client.get("/admin/teams")).assert_forbidden()
        await grant_role(user, OPERATOR)
        (await client.get("/admin/teams")).assert_ok()
"""

_STANDARDS_COMMENT = """    contract_app_structure(client.app, exempt=())


# When the first model belongs to a team (with the mixin TeamOwned), add this test. It fails for
# a model that looks like a team's but lacks the mixin, so that no team sees another's records.
# Without any TeamOwned model it has nothing to check and fails, so it isn't here yet.
#
#     from karu_contrib.teams.testing import contract_team_models
#
#     from app.models import Base
#
#     def test_records_of_teams_are_kept_apart() -> None:
#         contract_team_models(Base)
"""

# The team pages are not of React, so their links load in full.
_DASHBOARD_TSX = """        <section className={CARD}>
          <h2 className="text-lg font-semibold text-ink">{_("Your teams")}</h2>
          {teams.length > 0 ? (
            <ul className="mt-2 divide-y divide-border">
              {teams.map((team) => (
                <li key={team.slug}>
                  <a
                    href={`/teams/${team.slug}/members`}
                    className="flex min-h-11 items-center font-medium wrap-anywhere text-accent hover:underline"
                  >
                    {team.name}
                  </a>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-1 text-ink-muted">{_("Make a team, and invite people to it.")}</p>
          )}
          <a
            href="/teams/new"
            className="mt-4 inline-flex min-h-11 items-center rounded-lg border border-field-border px-4 font-semibold text-ink hover:bg-surface-subtle"
          >
            {_("Make a team")}
          </a>
        </section>
"""  # noqa: E501 - TSX

_DASHBOARD_HTML = """\
    <section class="card">
      <h2>{{ _("Your teams") }}</h2>
      {% if teams %}
      <ul class="rows">
        {% for team in teams %}
        <li><a href="{{ route_path('teams.members.index', team.slug) }}">{{ team.name }}</a></li>
        {% endfor %}
      </ul>
      {% else %}
      <p class="muted">{{ _("Make a team, and invite people to it.") }}</p>
      {% endif %}
      <a class="button quiet" href="{{ route_path('teams.create') }}">{{ _("Make a team") }}</a>
    </section>
"""

# Two people.
_ICON = (
    "M9 11.5A3.2 3.2 0 1 0 9 5.1A3.2 3.2 0 0 0 9 11.5"
    "M3 19C3 15.8 5.5 14 9 14S15 15.8 15 19"
    "M15.5 5.4A3.2 3.2 0 0 1 15.5 11.2M17.5 14.4C19.7 15 21 16.7 21 19"
)

_PANEL_RULES = (
    Edit(
        _BOOTSTRAP,
        "The pages about the running app (failed jobs,\n    # the schedule, the cache) stay "
        "closed until you give can_operate= a rule.",
        "Teams, roles and the pages about the running\n    # app are only for those whose role "
        "may operate it: see app/roles.py.",
    ),
    Edit(
        _BOOTSTRAP,
        "    return AdminPackage(resources=(Resource(User, columns=(User.name, User.email)),))\n",
        "    return AdminPackage(\n"
        "        resources=(Resource(User, columns=(User.name, User.email)),),\n"
        "        pages=teams_pages(),\n"
        "        can_operate=can(OPERATE_APP),\n"
        "    )\n",
    ),
)

_LINKS = {
    True: (
        Edit(
            "resources/js/components/AccountMenu.tsx",
            '            {_("Home")}\n          </Link>\n',
            '            {_("Home")}\n          </Link>\n'
            "          {/* A page of karu-contrib[teams], not of React, so it loads in full. */}\n"
            '          <a href="/teams" className={LINK}>\n'
            '            {_("Teams")}\n'
            "          </a>\n",
        ),
        Edit(
            "resources/js/components/AppShell.tsx",
            "  ];\n\n  return (\n",
            "    {\n"
            '      href: "/teams",\n'
            '      label: _("Teams"),\n'
            f'      icon: "{_ICON}",\n'
            "      external: true,\n"
            "    },\n"
            "  ];\n\n  return (\n",
        ),
    ),
    False: (
        Edit(
            "resources/views/partials/account_menu.html",
            '{{ _("Home") }}</a>\n',
            '{{ _("Home") }}</a>\n'
            '  <a href="{{ route_path(\'teams.index\') }}">{{ _("Teams") }}</a>\n',
        ),
        Edit(
            "resources/views/layouts/app.html",
            "\n] %}\n",
            f'\n  ("teams.index", _("Teams"), "{_ICON}"),\n] %}}\n',
        ),
    ),
}


_DASHBOARD = "app/handlers/dashboard.py"
_DASHBOARD_TEAMS = (
    '[{"name": m.team.name, "slug": m.team.slug} for m in await teams_of(signed_in())]'
)


def _dashboard_edits(*, react: bool) -> tuple[Edit, ...]:
    """List the user's teams on the dashboard, or point them to making one."""
    if react:
        return (
            Edit(
                _DASHBOARD,
                "from karu import inertia\n",
                "from karu import inertia\nfrom karu.auth import user as signed_in\n",
            ),
            Edit(
                _DASHBOARD,
                "from karu.web import Request, Response\n",
                "from karu.web import Request, Response\nfrom karu_contrib.teams import teams_of\n",
            ),
            Edit(
                _DASHBOARD,
                '    return await inertia.render("Dashboard/Index", {}, request=request)\n',
                f"    teams = {_DASHBOARD_TEAMS}\n"
                '    return await inertia.render("Dashboard/Index", {"teams": teams}, '
                "request=request)\n",
            ),
            Edit(
                "resources/js/pages/Dashboard/Index.tsx",
                "export default function Index() {\n",
                "type Team = { name: string; slug: string };\n\n"
                "export default function Index({ teams }: { teams: Team[] }) {\n",
            ),
            Edit(
                "resources/js/pages/Dashboard/Index.tsx",
                "        {/* Your cards go here. */}\n",
                "        {/* Your cards go here. */}\n" + _DASHBOARD_TSX,
            ),
        )
    return (
        Edit(
            _DASHBOARD,
            "from karu.view import view\n",
            "from karu.auth import user as signed_in\nfrom karu.view import view\n",
        ),
        Edit(
            _DASHBOARD,
            "from karu.web import Request, Response\n",
            "from karu.web import Request, Response\nfrom karu_contrib.teams import teams_of\n",
        ),
        Edit(
            _DASHBOARD,
            '    return view("pages/dashboard/index")\n',
            f"    teams = {_DASHBOARD_TEAMS}\n"
            '    return view("pages/dashboard/index", {"teams": teams})\n',
        ),
        Edit(
            "resources/views/pages/dashboard/index.html",
            "    {# Your cards go here. #}\n",
            "    {# Your cards go here. #}\n" + _DASHBOARD_HTML,
        ),
    )


def _bootstrap_edits(*, admin: bool) -> tuple[Edit, ...]:
    package = "TeamsPackage(roles=APP_ROLES, team_roles=TEAM_ROLES)"
    imports = "from karu_contrib.teams import TeamsPackage\n"
    roles = "APP_ROLES, TEAM_ROLES"
    packages = Edit(
        _BOOTSTRAP, "        env=env,\n", f"        env=env,\n        packages=({package},),\n"
    )
    if admin:
        imports = (
            "from karu_contrib.teams import TeamsPackage, can\n"
            "from karu_contrib.teams.admin import teams_pages\n"
        )
        roles = "APP_ROLES, OPERATE_APP, TEAM_ROLES"
        packages = Edit(
            _BOOTSTRAP, "packages=(_admin_panel(),)", f"packages=({package}, _admin_panel())"
        )
    return (
        Edit(_BOOTSTRAP, "\n\nfrom app.commands import", f"\n{imports}\nfrom app.commands import"),
        Edit(
            _BOOTSTRAP,
            "from app.models import User\n",
            f"from app.models import User\nfrom app.roles import {roles}\n",
        ),
        packages,
        *(_PANEL_RULES if admin else ()),
    )


def _schedule_edit(*, admin: bool) -> Edit:
    # The template's placeholder, or the line that add_admin put in its place.
    last = '"--days=365").daily()\n' if admin else "    del schedule\n"
    prune = (
        "    # Invitations hold the addresses of people who may never have signed up.\n"
        '    schedule.command("teams:prune-invitations").daily()\n'
    )
    return Edit("app/commands/schedule.py", last, (last if admin else "") + prune)


def add_teams(target: Path, *, react: bool, admin: bool) -> None:
    """Turn teams on in the app at ``target``, after ``add_auth`` and ``add_admin``."""
    apply_edits(
        target,
        (
            *_bootstrap_edits(admin=admin),
            *_LINKS[react],
            *_dashboard_edits(react=react),
            Edit(
                "tests/test_standards.py",
                "    contract_app_structure(client.app, exempt=())\n",
                _STANDARDS_COMMENT,
            ),
            _schedule_edit(admin=admin),
        ),
    )
    (target / "app" / "roles.py").write_text(_ROLES, encoding="utf-8")
    imports = "from karu_contrib.teams import grant_role, team_role, teams_of\n"
    roles = "OPERATOR, TEAM_MEMBER"
    if not admin:
        imports = "from karu_contrib.teams import team_role, teams_of\n"
        roles = "TEAM_MEMBER"
    test = _TEST.replace("%IMPORTS%", imports).replace("%ROLES%", roles)
    (target / "tests" / "feature" / "test_teams.py").write_text(
        test + (_PANEL_TEST if admin else ""), encoding="utf-8"
    )


def readme_teams(*, admin: bool) -> str:
    """The README section about teams."""
    operator = (
        "\nThe admin panel shows teams, roles and how the app runs only to operators. After\n"
        "`admin:grant`, make yourself one:\n\n"
        "```bash\n"
        "uv run python main.py teams:grant you@example.com operator\n"
        "```\n"
    )
    return (
        "\n## Teams\n\n"
        "Signed-in users make teams and invite each other at `/teams`. `TeamsPackage` in\n"
        "`app/bootstrap.py` turns this on, and the roles are in `app/roles.py`. An invitation\n"
        "is a mail: it is printed where `serve` runs (`queue:work` with Redis) until you set\n"
        "`MAIL_MAILER`.\n"
        f"{operator if admin else ''}\n"
        "To give each team records of its own, such as projects:\n\n"
        "1. Run `uv run python main.py make:model Project name:string --team -m`. The model\n"
        "   gets the mixin `TeamOwned`, and its table a `team_id`.\n"
        "2. Put its routes below `/teams/{team}`, behind `Authenticate()` and `InTeam()`, and\n"
        "   check what a member may do with `team_can(...)`. Name each permission in a role of\n"
        "   `TEAM_ROLES`.\n"
        "3. Add the test that `tests/test_standards.py` shows in a comment.\n\n"
        "Only the database queries of a session are limited to the team. The guide\n"
        "`validation-and-security.md` says what else to do, and the guide of\n"
        "[karu-contrib[teams]](https://github.com/antosubash/karu-contrib/blob/main/docs/teams.md)\n"
        "says the rest.\n"
    )
