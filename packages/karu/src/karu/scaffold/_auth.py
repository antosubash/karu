"""Adds the ready-made login of ``karu new --auth`` to an app that was just written.

``_auth_template/`` holds the new files: ``shared/`` for every app, ``react/`` and ``ssr/`` for one
kind. A ``.jinja`` file differs between the kinds in a few lines. The files that an app has anyway
are changed in place, so that they exist only once.
"""

from __future__ import annotations

from importlib.resources.abc import Traversable
from pathlib import Path

from jinja2 import Environment, StrictUndefined

from karu.scaffold._common import walk_files
from karu.scaffold._edits import Edit, apply_edits

__all__ = ["AUTH_FILES_FROM_REACT", "add_auth", "readme_accounts"]

# What a React app has anyway, and a --jinja app only needs for its users.
AUTH_FILES_FROM_REACT = ("app/models", "app/database/migrations")


_USER = "app/models/user.py"
_MIGRATIONS = "app/database/migrations/__init__.py"
_WEB = "app/routes/web.py"
_BOOTSTRAP = "app/bootstrap.py"

_MEMBER_ROUTES = '''

def _member_routes(router: Router) -> None:
    """Pages for users with a verified address. Add yours here."""
    router.get("/dashboard", dashboard.index).name("dashboard")
'''

_SHARED_EDITS = (
    # The installed app opens where signed-in users work, and asks others to log in.
    Edit(_BOOTSTRAP, "pwa=PWA(),", 'pwa=PWA(start_url="/dashboard"),'),
    Edit(_USER, "from karu import orm\n", "from karu import orm\nfrom karu.dates import now\n"),
    Edit(
        _USER,
        "    def auth_id(self)",
        "    def auth_email(self) -> str:\n"
        "        return self.email\n\n"
        "    def has_verified_email(self) -> bool:\n"
        "        return self.email_verified_at is not None\n\n"
        "    def mark_email_as_verified(self) -> None:\n"
        "        self.email_verified_at = now()\n\n"
        "    def auth_id(self)",
    ),
    Edit(
        _MIGRATIONS,
        "import MIGRATION as CREATE_USERS\n",
        "import MIGRATION as CREATE_USERS\n"
        "from app.database.migrations.m20260101000001_create_password_reset_tokens import (\n"
        "    MIGRATION as CREATE_PASSWORD_RESET_TOKENS,\n"
        ")\n",
    ),
    Edit(_MIGRATIONS, "= (CREATE_USERS,)", "= (CREATE_USERS, CREATE_PASSWORD_RESET_TOKENS)"),
    Edit(
        _WEB,
        "from karu.config import",
        "from karu.auth import Authenticate, RequireVerifiedEmail\nfrom karu.config import",
    ),
)

_REACT_EDITS = (
    Edit(
        _WEB,
        "from app.handlers import greetings, not_found, welcome\n"
        "from app.middleware import ShareInertiaProps\n",
        "from app.handlers import dashboard, greetings, not_found, welcome\n"
        "from app.middleware import ShareInertiaProps\n"
        "from app.routes import auth\n",
    ),
    Edit(
        _WEB,
        '    router.post("/greetings", greetings.store).name("greetings.store")\n',
        '    router.post("/greetings", greetings.store).name("greetings.store")\n'
        "    auth.register(router)\n"
        "    router.middleware(Authenticate(), RequireVerifiedEmail()).group(_member_routes)\n"
        + _MEMBER_ROUTES,
    ),
    Edit(
        "resources/js/pages/Welcome.tsx",
        'import { useI18n } from "../hooks/useI18n";\n',
        'import { AccountMenu } from "../components/AccountMenu";\n'
        'import { useI18n } from "../hooks/useI18n";\n',
    ),
    Edit(
        "resources/js/pages/Welcome.tsx",
        "            <BrandLogo onDeep />\n          </span>\n",
        "            <BrandLogo onDeep />\n          </span>\n          <AccountMenu />\n",
    ),
)

_ACCOUNT_CSS = """\
.account { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem 1.25rem; }
.account a {
  display: inline-flex; align-items: center; min-height: 2.75rem; color: inherit; font-weight: 500;
  text-decoration: none;
}
.account a:hover { text-decoration: underline; }
.account .sign-up {
  padding-inline: .9rem;
  border: 1px solid; border-radius: var(--karu-radius);
}
.account button { margin: 0; }
.arrive .account button { color: inherit; background: none; border-color: currentColor; }

"""
_FIELD_CSS = """\
.hint { margin-block: .4rem 0; font-size: .875rem; color: var(--karu-ink-muted); }
.password { position: relative; }
.password input { padding-inline-end: 3.25rem; }
.password input::-ms-reveal { display: none; }
.password button {
  position: absolute; inset-inline-end: 2px; inset-block: 0; width: 2.75rem; margin: auto;
  padding: 0; color: var(--karu-ink-muted); background: none;
}
.password button:hover { color: var(--karu-ink); background: none; }
.password button[aria-pressed="true"] { color: var(--karu-accent); }
.password button[hidden] { display: none; }
.password svg {
  width: 1.25rem; height: 1.25rem;
  fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round;
}
.password [aria-pressed="false"] .hide { display: none; }
"""

_SSR_EDITS = (
    Edit(
        _WEB,
        "from app.handlers import home\n",
        "from app.handlers import dashboard, home\nfrom app.routes import auth\n",
    ),
    Edit(
        _WEB,
        '    router.post("/", home.store).name("home.store")\n',
        '    router.post("/", home.store).name("home.store")\n'
        "    auth.register(router)\n"
        "    router.middleware(Authenticate(), RequireVerifiedEmail()).group(_member_routes)\n"
        + _MEMBER_ROUTES,
    ),
    Edit(
        _BOOTSTRAP,
        "from karu.config import Config, Env\n",
        "from karu.auth import ModelUsers, via\nfrom karu.config import Config, Env\n",
    ),
    Edit(
        _BOOTSTRAP,
        "from app.routes import channels, web\n",
        "from app.models import User\nfrom app.routes import channels, web\n",
    ),
    Edit(
        _BOOTSTRAP,
        "        StartSession(),\n",
        "        StartSession(),\n"
        "        # Every page knows who is logged in.\n"
        "        via(lambda r: r.app.session_guard.authenticate_request(r)).optional(),\n",
    ),
    Edit(
        _BOOTSTRAP,
        "        jobs=JOBS,\n",
        "        jobs=JOBS,\n"
        '        users=ModelUsers(User, remember_token_col="remember_token_hash"),  # noqa: S106\n',
    ),
    Edit(
        "resources/views/layouts/base.html",
        "    </a>\n    {% block intro %}",
        "    </a>\n    {% block account %}\n"
        '    {% include "partials/account_menu.html" %}\n    {% endblock %}\n'
        "    {% block intro %}",
    ),
    Edit(
        "public/css/app.css",
        "/* Forms */\n",
        _ACCOUNT_CSS + "/* Forms */\n" + _FIELD_CSS,
    ),
)


def add_auth(overlay: Traversable, target: Path, *, react: bool) -> None:
    """Write the login's files into the app at ``target`` and wire them up."""
    jinja = Environment(  # noqa: S701 - it writes Python files, not HTML
        trim_blocks=True, keep_trailing_newline=True, undefined=StrictUndefined
    )
    for part in ("shared", "react" if react else "ssr"):
        for source, relative in walk_files(overlay.joinpath(part)):
            text = source.read_text(encoding="utf-8")
            if relative.endswith(".jinja"):
                relative = relative.removesuffix(".jinja")
                text = jinja.from_string(text).render(react=react)
            out = target / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
    apply_edits(target, _SHARED_EDITS + (_REACT_EDITS if react else _SSR_EDITS))


def readme_accounts() -> str:
    """The README section about the login."""
    return (
        "\n## Accounts\n\n"
        "Visitors can sign up, verify their address, log in and out, and reset their password.\n"
        "The routes are in `app/routes/auth.py`. Add pages for signed-in users to\n"
        "`_member_routes` in `app/routes/web.py`.\n\n"
        "Mails are printed where `serve` runs until you set `MAIL_MAILER`. The links in them\n"
        "start with `APP_URL`, so set it to the address you browse. The guide\n"
        "`authentication.md` says how it works.\n"
    )
