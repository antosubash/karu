"""Pure-Python Jinja2 template files for `karu new --jinja`."""

from __future__ import annotations

from karu.scaffold._common import GITIGNORE, MAIN_PY, MIGRATIONS_INIT, TESTS_CONFTEST

__all__ = ["SSR_TEMPLATE_FILES"]

_APP_CSS = """\
/* The look of the app. This file is yours: change what you like.
   The colors, fonts and corners (--karu-*) come from Brand in app/bootstrap.py.
   Rules in :where() are defaults that any class of your own overrides. */
* { box-sizing: border-box; }
:root {
  font: 1rem/1.55 var(--karu-font-sans);
  background: var(--karu-bg);
  color: var(--karu-ink);
}
body {
  margin: 0; min-height: 100dvh; overflow-wrap: break-word;
  padding-block-end: var(--karu-pwa-notice, 0px); /* room for Karu's notice about saved forms */
}
main { max-width: 44rem; margin-inline: auto; padding-block: 2rem 3rem; }
.top, main {
  padding-left: max(1rem, env(safe-area-inset-left, 0px));
  padding-right: max(1rem, env(safe-area-inset-right, 0px));
}
[hidden] { display: none; }
/* The browser scrolls a field clear of what is at the end of the screen. */
html { scroll-padding-block-end: calc(5rem + var(--karu-pwa-notice, 0px)); }
h1, h2, h3 { line-height: 1.25; letter-spacing: -.015em; margin-block: 0 .5rem; }
h1 { font-size: clamp(1.6rem, 1.3rem + 1.5vw, 2.1rem); }
p, ul, ol { margin-block: 0 1rem; }
h2 { margin-block-start: 1.5rem; }
h3 { margin-block-start: 1.25rem; }
:where(a) { color: var(--karu-accent); text-underline-offset: .2em; }
img { max-width: 100%; height: auto; }
:focus-visible { outline: 3px solid var(--karu-focus); outline-offset: 2px; }

/* Page header */
.top {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: .5rem 1.25rem; min-height: 3.75rem;
  background: var(--karu-surface); border-block-end: 1px solid var(--karu-border);
}
/* The header reaches under the status bar of an installed app. */
.top {
  padding-top: env(safe-area-inset-top, 0px);
  min-height: calc(3.75rem + env(safe-area-inset-top, 0px));
}
.brand {
  display: inline-flex; align-items: center; gap: .6rem; min-height: 2.75rem;
  color: inherit; font-weight: 700; text-decoration: none;
}
.brand img { display: block; height: 1.75rem; width: auto; }
.brand-mark {
  display: grid; place-items: center; width: 1.75rem; height: 1.75rem;
  color: var(--karu-on-accent); background: var(--karu-accent);
  border-radius: calc(var(--karu-radius) * .7);
}
.skip { position: absolute; inset-block-start: -4rem; inset-inline-start: 1rem; }
.skip:focus {
  inset-block-start: .5rem; padding: .6rem 1rem;
  background: var(--karu-surface); border-radius: var(--karu-radius);
}

/* Forms */
:where(label) { display: block; margin-block: 1rem .35rem; font-weight: 550; }
:where(input:not([type="checkbox"], [type="radio"], [type="range"], [type="color"],
  [type="file"], [type="image"], [type="submit"], [type="button"], [type="reset"]),
  textarea, select) {
  display: block; width: 100%; min-height: 2.75rem; padding: .6rem .8rem;
  font: inherit; font-size: max(1rem, 16px); color: inherit;
  background: var(--karu-surface); border: 1px solid var(--karu-field-border);
  border-radius: var(--karu-radius);
}
:where([type="checkbox"], [type="radio"]) {
  width: 1.2rem; height: 1.2rem; margin: 0; flex: none; accent-color: var(--karu-accent);
}
:where(label:has(> [type="checkbox"], > [type="radio"])) {
  display: flex; align-items: center; gap: .6rem; min-height: 2.75rem;
  margin-block: .25rem; font-weight: 400;
}
:where([type="checkbox"] + label, [type="radio"] + label) {
  display: inline-block; margin: 0; margin-inline-start: .4rem; font-weight: 400;
}
:where([type="file"]) { display: block; width: 100%; font: inherit; }
:where(fieldset) {
  min-width: 0; margin: 1.25rem 0 0; padding: .25rem 1rem .75rem;
  border: 1px solid var(--karu-border); border-radius: var(--karu-radius);
}
:where(legend) { padding-inline: .35rem; margin-inline-start: -.35rem; font-weight: 550; }
::file-selector-button {
  min-height: 2.75rem; margin-inline-end: .75rem; padding-inline: 1rem;
  font: inherit; font-weight: 600; color: var(--karu-ink); background: var(--karu-surface);
  border: 1px solid var(--karu-field-border); border-radius: var(--karu-radius); cursor: pointer;
}
[aria-invalid="true"] { border-color: var(--karu-danger); }
.field-error { margin-block: .35rem 0; color: var(--karu-danger); font-weight: 500; }

/* Buttons, and links that look like one */
:where(button, [type="submit"], .button) {
  display: inline-flex; align-items: center; justify-content: center;
  min-height: 2.75rem; padding: .55rem 1.15rem;
  font: inherit; font-weight: 600; text-decoration: none; cursor: pointer;
  color: var(--karu-on-accent); background: var(--karu-accent);
  border: 1px solid transparent; border-radius: var(--karu-radius);
}
:where(button:hover, [type="submit"]:hover, .button:hover) { background: var(--karu-accent-hover); }
:where(button:disabled, [type="submit"]:disabled) { opacity: .6; cursor: not-allowed; }
.quiet, .secondary {
  color: var(--karu-ink); background: var(--karu-surface); border-color: var(--karu-field-border);
}
.quiet:hover, .secondary:hover { background: var(--karu-surface-subtle); }
.danger, .danger:hover { color: var(--karu-on-danger); background: var(--karu-danger); }
form > :where(button, [type="submit"]) { margin-block-start: 1.25rem; }

/* Cards and messages */
.card {
  padding: clamp(1.25rem, 4vw, 1.75rem);
  background: var(--karu-surface); border: 1px solid var(--karu-border);
  border-radius: calc(var(--karu-radius) * 1.5);
}
.card > :first-child, .card > form > label:first-of-type { margin-block-start: 0; }
.card > :last-child { margin-block-end: 0; }
.card + .card { margin-block-start: 1rem; }
.muted { color: var(--karu-ink-muted); }
.notice, .warning, .problem {
  padding: .75rem 1rem; font-weight: 500; border: 1px solid; border-radius: var(--karu-radius);
}
.notice { color: var(--karu-success); background: var(--karu-success-surface); }
.warning { color: var(--karu-warning); background: var(--karu-warning-surface); }
.problem { color: var(--karu-danger); background: var(--karu-danger-surface); }

/* Tables. Put a wide one in <div class="scroll">, so that it scrolls and not the page. */
:where(table) { width: 100%; margin-block: 0 1rem; border-collapse: collapse; }
:where(th, td) {
  padding: .6rem .75rem; text-align: start; vertical-align: top;
  border-block-end: 1px solid var(--karu-border);
}
:where(th, td):first-child { padding-inline-start: 0; }
:where(th, td):last-child { padding-inline-end: 0; }
:where(th) { font-weight: 600; color: var(--karu-ink-muted); }
.scroll { overflow-x: auto; }

/* The installed app. Its button is at the end of the page, so nothing moves when it shows. */
.install { margin-block: 2rem 0; }
.install.muted { display: flex; align-items: center; gap: .5rem; }
.install.muted[hidden] { display: none; }
/* After the content. On a long page it stays in sight at the end of the screen. */
.offline {
  position: sticky;
  inset-block-end: calc(max(1rem, env(safe-area-inset-bottom, 0px)) + var(--karu-pwa-notice, 0px));
  width: fit-content; max-width: calc(100% - 2rem); margin: 1rem auto; text-align: center;
  pointer-events: none;
}
"""

_BASE_HTML = """\
{% set scheme = brand.tokens.color_scheme %}
{% set mode = theme_mode() or (scheme if scheme != "light dark" else "") %}
<!doctype html>
<html lang="{{ locale() }}" dir="{{ text_direction() }}"\
{% if mode %} data-theme="{{ mode }}"{% endif %}>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  {% block head %}{{ head().title(title | default(brand.name, true) | striptags).render() }}\
{% endblock %}
  <link rel="stylesheet" href="{{ theme_stylesheet() }}">
  <link rel="stylesheet" href="{{ asset('css/app.css') }}">
  {{ pwa_head() }}
</head>
<body>
  <a class="skip" href="#content">{{ _("Skip to the content") }}</a>
  <header class="top">
    <a class="brand" href="/">
      {% if brand.logo %}
      <picture>
        {% if brand.logo_dark and mode != "light" %}
        <source srcset="{{ brand.logo_dark | replace(' ', '%20') }}"\
{% if not mode %} media="(prefers-color-scheme: dark)"{% endif %}>
        {% endif %}
        <img src="{{ brand.logo }}" alt="{{ brand.name }}">
      </picture>
      {% else %}
      <span class="brand-mark" aria-hidden="true">{{ brand.name[:1] | upper }}</span>
      {{ brand.name }}
      {% endif %}
    </a>
  </header>
  <main id="content">
    {% if flash("error") %}<p class="problem" role="alert">{{ flash("error") }}</p>{% endif %}
    {% if flash("status") %}<p class="notice" role="status">{{ flash("status") }}</p>{% endif %}
    {% block content %}{% endblock %}
    {# Karu shows these when the browser can do what they are for. #}
    <p class="install"><button type="button" class="quiet" data-pwa-install hidden>\
{{ _("Install app") }}</button></p>
    <p class="install muted" data-pwa-install-help hidden>\
{{ _('To install this app, open the share menu and choose "Add to Home Screen".') }}
      <button type="button" class="quiet" data-pwa-install-dismiss aria-label="{{ _("Dismiss") }}">
        <span aria-hidden="true">&times;</span></button></p>
  </main>
  <p class="offline warning" role="status" data-pwa-offline hidden>{{ _("You are offline.") }}</p>
</body>
</html>
"""

_HOME_HTML = """\
{% extends "layouts/base.html" %}
{% block content %}
  <h1>{{ _("Welcome to {name}", name=brand.name) }}</h1>
  <p class="muted">{{ _("Pages rendered with Jinja2, powered by Karu.") }}</p>
  <div class="card">
    <form method="post" action="/">
      {{ csrf_field() }}
      {% set problem = error("name") %}
      <label for="name">{{ _("Your name") }}</label>
      <input id="name" name="name" value="{{ old('name') }}" autocomplete="name"\
{% if problem %} aria-invalid="true" aria-describedby="name-error" autofocus{% endif %}>
      {% if problem %}<p class="field-error" id="name-error">{{ problem }}</p>{% endif %}
      <button>{{ _("Say hello") }}</button>
    </form>
  </div>
{% endblock %}
"""

SSR_TEMPLATE_FILES: dict[str, str] = {
    ".env.example": (
        "APP_ENV=local\n"
        "APP_DEBUG=true\n"
        "APP_URL=http://localhost:8000\n"
        "APP_KEY=\n"
        "# DB_URL=sqlite+aiosqlite:///storage/karu.db  # default; relative to the app root\n"
        "# CACHE_DRIVER=file\n"
        "# SESSION_DRIVER=file\n"
        "# SETTINGS_STORE=memory  # memory | database (needs settings_migration())\n"
        "SESSION_SECURE_COOKIE=false\n"
        "# TRUSTED_PROXIES=  # fail-closed; set proxy IPs/CIDRs (e.g. 127.0.0.1,::1)\n"
        "# S3_FORCE_PATH_STYLE=true  # required for MinIO/RustFS path-style endpoints\n"
        "# MAIL_MAILER=log\n"
        "# MAIL_HOST=127.0.0.1\n"
        "# MAIL_PORT=587\n"
        "# MAIL_START_TLS=false  # local Mailpit/SMTP catchers (default: true)\n"
    ),
    ".gitignore": GITIGNORE,
    "README.md": (
        "# {{app_name}}\n\n"
        "Classic Jinja2 app built with Karu (pure Python, no Node/Vite).\n\n"
        "## Quickstart\n\n"
        "```bash\n"
        "uv sync\n"
        "uv run python main.py migrate\n"
        "uv run python main.py serve --reload\n"
        "uv run pytest\n"
        "```\n\n"
        "The app is installable and has a page for when there is no connection: `pwa=PWA()` in\n"
        "`app/bootstrap.py` and `pwa_head()` in the layout. See the guide `pwa.md`.\n"
    ),
    "main.py": MAIN_PY,
    "app/database/migrations/__init__.py": MIGRATIONS_INIT,
    "app/__init__.py": '"""{{app_name}} Jinja2 package."""\n',
    "app/bootstrap.py": (
        '"""Application wiring for the {{app_name}} Jinja2 app."""\n\n'
        "from __future__ import annotations\n\n"
        "from dataclasses import replace\n"
        "from pathlib import Path\n\n"
        "from karu import App, Options, Registrar, Routes\n"
        "from karu.config import Config, Env\n"
        "from karu.i18n import SetLocale\n"
        "from karu.middleware import MiddlewareStacks\n"
        "from karu.pwa import PWA, OncePerSubmission\n"
        "from karu.session import EncryptCookies, StartSession, ValidateCSRFToken\n"
        "from karu.view import ViewEngine\n\n"
        "from app.commands import COMMANDS, schedule\n"
        "from app.database.migrations import MIGRATIONS\n"
        "from app.database.seeders import SEEDERS\n"
        "from app.jobs import JOBS\n"
        "from app.listeners import LISTENERS\n"
        "from app.routes import channels, web\n"
        "from app.services import Services\n\n"
        '__all__ = ["APP_ROOT", "create_app", "create_options"]\n\n'
        "APP_ROOT = Path(__file__).resolve().parent.parent\n\n\n"
        "def _configure(cfg: Config, env: Env) -> Config:\n"
        "    del env\n"
        '    return replace(cfg, app=replace(cfg.app, name="{{app_name}}"))\n\n\n'
        "def _configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:\n"
        "    del cfg\n"
        "    # The browser's language, also for a 404 or 405; then the visitor's own choice.\n"
        "    stacks.global_.append(SetLocale())\n"
        "    stacks.web.append(\n"
        "        EncryptCookies(),\n"
        "        StartSession(),\n"
        "        SetLocale(),\n"
        "        ValidateCSRFToken(),\n"
        "        OncePerSubmission(),  # for forms that wait for a connection\n"
        "    )\n\n\n"
        "def _configure_views(engine: ViewEngine) -> None:\n"
        "    del engine\n\n\n"
        "def register(registrar: Registrar) -> None:\n"
        '    """Add shared services and broadcast channels after all packages have registered."""\n'
        "    registrar.services(Services.build(registrar.env))\n"
        "    channels.register(registrar)\n\n\n"
        "def create_options(env: Env | None = None) -> Options:\n"
        '    """Build Karu Options (tests pass a testing ``env``; otherwise APP_ROOT/.env)."""\n'
        "    return Options(\n"
        "        env=env,\n"
        "        configure=_configure,\n"
        "        base_path=APP_ROOT,\n"
        "        pwa=PWA(),\n"
        '        locales_path=str(APP_ROOT / "locales"),\n'
        "        migrations=MIGRATIONS,\n"
        "        seeders=SEEDERS,\n"
        "        commands=COMMANDS,\n"
        "        schedule=schedule.register,\n"
        "        listeners=LISTENERS,\n"
        "        jobs=JOBS,\n"
        '        routes=Routes(web=web.register, bare=web.register_bare, ready="/ready"),\n'
        "        register=register,\n"
        "        middleware=_configure_middleware,\n"
        "        configure_views=_configure_views,\n"
        "    )\n\n\n"
        "def create_app() -> App:\n"
        '    """Build the App for an ASGI server (uvicorn --factory)."""\n'
        "    return App(create_options())\n"
    ),
    "app/routes/web.py": (
        '"""Browser-facing web routes for {{app_name}}."""\n\n'
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n"
        "from karu.config import Config\n"
        "from karu.routing import Router\n"
        "from karu.storage import mount_storage_routes\n"
        "from karu.web import public_asset_handler\n\n"
        "from app.handlers import home\n\n"
        '_PUBLIC_ROOT = Path(__file__).resolve().parents[2] / "public"\n\n\n'
        "def register(router: Router, cfg: Config) -> None:\n"
        '    """Register Jinja2 web routes."""\n'
        "    del cfg\n"
        '    router.get("/", home.index).name("home")\n'
        '    router.post("/", home.store).name("home.store")\n\n\n'
        "def register_bare(router: Router, cfg: Config) -> None:\n"
        '    """Register stateless routes outside the session/cookie middleware stack."""\n'
        "    del cfg\n"
        '    router.get("/static/{path:path}", public_asset_handler(_PUBLIC_ROOT))\n'
        '    mount_storage_routes(router, "public")  # what disk("public").url() points to\n'
    ),
    "app/handlers/__init__.py": '"""HTTP handlers for {{app_name}}."""\n',
    "app/handlers/home.py": (
        '"""Home page handlers."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Annotated\n\n"
        "from karu.i18n import gettext as _\n"
        "from karu.session import current_session\n"
        "from karu.validation import validate_request\n"
        "from karu.view import view\n"
        "from karu.web import Request, Response, redirect\n"
        "from pydantic import BaseModel, StringConstraints\n\n\n"
        "class GreetingForm(BaseModel):\n"
        '    """What a visitor may send."""\n\n'
        "    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]\n\n\n"
        "async def index(request: Request) -> Response:\n"
        '    """Render the welcome page."""\n'
        "    del request\n"
        '    return view("pages/home")\n\n\n'
        "async def store(request: Request) -> Response:\n"
        '    """Greet the visitor on the next page."""\n'
        "    form = await validate_request(request, GreetingForm)\n"
        "    if (session := current_session()) is not None:\n"
        '        session.flash("status", _("Hello {name}!", name=form.name))\n'
        '    return redirect("/", status=303)\n'
    ),
    "tests/conftest.py": TESTS_CONFTEST,
    "public/css/app.css": _APP_CSS,
    "resources/views/layouts/base.html": _BASE_HTML,
    "resources/views/pages/home.html": _HOME_HTML,
    "tests/feature/test_home.py": (
        '"""Feature tests for the {{app_name}} home page."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.testing import TestClient\n\n\n"
        "async def test_home_renders_a_csrf_protected_form(client: TestClient) -> None:\n"
        '    (await client.get("/up")).assert_ok()\n'
        '    (await client.get("/ready")).assert_ok()\n'
        '    home = await client.as_browser().get("/")\n'
        "    home.assert_ok()\n"
        '    home.assert_see("Welcome to")  # followed by APP_NAME\n'
        "    home.assert_see('name=\"_token\"')\n"
        '    home.assert_dont_see(\'name="_token" value=""\')\n\n\n'
        "async def test_the_form_greets_a_visitor(client: TestClient) -> None:\n"
        "    with client.as_browser(), client.without_csrf():\n"
        '        (await client.post("/", data={"name": "Ada"})).assert_redirect("/")\n'
        '        (await client.get("/")).assert_see("Hello Ada!")\n\n\n'
        "async def test_the_form_needs_a_name(client: TestClient) -> None:\n"
        "    with client.without_csrf():\n"
        '        refused = await client.post_json("/", {"name": " "})\n'
        '    refused.assert_validation_errors(["name"])\n'
        "    with client.as_browser(), client.without_csrf():\n"
        '        await client.post("/", data={"name": ""})\n'
        '        form = await client.get("/")\n'
        '    form.assert_see(\'aria-invalid="true" aria-describedby="name-error"\')\n\n\n'
        "async def test_stylesheet_is_served(client: TestClient) -> None:\n"
        '    css = await client.get("/static/css/app.css")\n'
        "    css.assert_ok()\n"
        '    assert "text/css" in css.headers.get("content-type", "")\n'
    ),
}
