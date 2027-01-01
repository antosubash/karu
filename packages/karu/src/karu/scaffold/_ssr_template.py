"""Pure-Python Jinja2 template files for `karu new --jinja`."""

from __future__ import annotations

from karu.scaffold._common import GITIGNORE, MAIN_PY, MIGRATIONS_INIT, TESTS_CONFTEST

__all__ = ["SSR_TEMPLATE_FILES"]

_APP_CSS = """\
/* The look of the app. This file is yours: change what you like.
   The colors, fonts and corners (--karu-*) come from Brand in app/bootstrap.py.
   Rules in :where() are defaults that any class of your own overrides. */
* { box-sizing: border-box; }
/* What a notch or the corners of the screen take at the start and the end of a line. */
:root {
  --safe-start: env(safe-area-inset-left, 0px);
  --safe-end: env(safe-area-inset-right, 0px);
}
[dir="rtl"] {
  --safe-start: env(safe-area-inset-right, 0px);
  --safe-end: env(safe-area-inset-left, 0px);
}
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
.brand img { display: block; height: 1.75rem; width: auto; object-fit: contain; }
.brand-mark {
  width: 1.875rem; height: 1.875rem; flex: none;
  fill: none; stroke: var(--karu-accent); stroke-width: 3.6;
}
.skip { position: absolute; inset-block-start: -4rem; inset-inline-start: 1rem; }
.skip:focus {
  inset-block-start: .5rem; padding: .6rem 1rem;
  background: var(--karu-surface); border-radius: var(--karu-radius);
}

/* A page where people arrive: its header is a panel with the kolam of the app. A page asks for it
   with {% block look %}arrive{% endblock %}. */
.arrive .top {
  --karu-focus: var(--karu-on-accent-deep);
  position: relative; overflow: hidden; align-content: space-between; border: 0;
  padding-block-start: calc(.5rem + env(safe-area-inset-top, 0px));
  color: var(--karu-on-accent-deep); background: var(--karu-accent-deep);
}
.arrive .top > * { position: relative; }
.arrive .top :where(a) { color: inherit; }
.arrive .brand-mark { stroke: currentColor; }
.arrive .brand .on-white {
  height: 2.25rem; padding: .25rem; background: var(--karu-on-accent-deep);
  border-radius: calc(var(--karu-radius) * .7);
}
.arrive .top::before {
  content: ""; position: absolute; aspect-ratio: 1; pointer-events: none;
  width: min(19rem, 36svh); inset-block-start: 4rem; inset-inline-end: -2.75rem;
  background: color-mix(in oklab, var(--karu-accent-deep) 40%, var(--karu-on-accent-deep));
  mask: var(--karu-kolam, linear-gradient(#0000, #0000)) center / contain no-repeat;
}

/* The home page */
.welcome .top { min-height: min(36rem, 75svh); padding-block-end: 2rem; }
.welcome main { max-width: 80rem; }
.intro { flex: 1 0 100%; padding-block-start: 10rem; }
.intro > * { max-width: 36rem; }
.intro h1 {
  font-size: clamp(2.25rem, 1.6rem + 3vw, 3.75rem); line-height: 1.05; text-wrap: balance;
}
.intro p { margin: 0; font-size: 1.125rem; }
.start { display: grid; gap: 1.5rem 3rem; }
.start > * { min-width: 0; }
.start form :is(button, input:not([type="checkbox"], [type="radio"])) { min-height: 3rem; }
.start h2 { margin-block: 0 .5rem; font-size: 1.125rem; }
.steps { margin: .75rem 0 0; padding: 0; list-style: none; border-block-start: 1px solid; }
.steps, .steps li { border-color: var(--karu-border); }
.steps li {
  display: grid; align-items: center; gap: .6rem 1.5rem;
  padding-block: 1.1rem; border-block-end: 1px solid var(--karu-border);
}
.steps h3, .steps p { margin: 0; font-size: 1rem; }
.steps code {
  justify-self: start; padding: .5rem .75rem; font: .875rem/1.5 var(--karu-font-mono);
  overflow-wrap: anywhere; background: var(--karu-surface-subtle);
  border-radius: calc(var(--karu-radius) * .8);
}
.start .card { align-self: start; }
@media (min-width: 40rem) {
  .arrive .top, .welcome main {
    padding-inline: max(2rem, var(--safe-start)) max(2rem, var(--safe-end));
  }
  .welcome .top { min-height: 30rem; padding-block-end: 2.5rem; }
  .welcome .top::before { width: 28rem; inset-inline-end: -6rem; }
  .intro > * { max-width: 28rem; }
  .steps li { grid-template-columns: 1fr 1.15fr; }
}
@media (min-width: 64rem) {
  .welcome .top, .welcome main { padding-inline: 3.5rem; }
  .welcome .top { min-height: 32.5rem; padding-block-end: 3.5rem; }
  .welcome .top::before { width: 35rem; inset-inline-end: 3rem; }
  .intro > * { max-width: 36rem; }
  .start { grid-template-columns: 1.55fr 1fr; }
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
.field-error {
  position: relative; margin-block: .35rem 0; padding-inline-start: 1.75rem;
  color: var(--karu-danger); font-weight: 500;
}
.field-error::before {
  content: ""; position: absolute; inset-block-start: .15rem; inset-inline-start: 0;
  width: 1.25rem; height: 1.25rem; background: currentColor;
  mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' \
fill='none' stroke='%23000' stroke-width='2' stroke-linecap='round' \
stroke-linejoin='round'%3E%3Cpath d='M12 4 2.8 19.5h18.4zM12 10v4.5M12 \
17.2v.1'/%3E%3C/svg%3E") center / contain no-repeat;
}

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
{% set look = self.look() | trim %}
{% set deep = "arrive" in look.split() %}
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
  {% block styles %}{% endblock %}
  {{ pwa_head() }}
</head>
<body class="{% block look %}{% endblock %}">
  <a class="skip" href="#content">{{ _("Skip to the content") }}</a>
  <header class="top">
    <a class="brand" href="/">
      {% if brand.logo %}
      <picture>
        {% if brand.logo_dark and (deep or mode != "light") %}
        <source srcset="{{ brand.logo_dark | replace(' ', '%20') }}"\
{% if not (mode or deep) %} media="(prefers-color-scheme: dark)"{% endif %}>
        {% endif %}
        <img src="{{ brand.logo }}" alt="{{ brand.name }}"\
{% if deep and not brand.logo_dark %} class="on-white"{% endif %}>
      </picture>
      {% else %}
      <svg class="brand-mark" viewBox="-31 -31 62 62" aria-hidden="true"><path d="\
M-10 0C-13 3 -16 6 -20 6C-23 6 -26 3 -26 0C-26 -3 -23 -6 -20 -6C-16 -6 -13 -3 -10 0C-8 2 \
-2 8 0 10C3 13 6 16 6 20C6 23 3 26 0 26C-3 26 -6 23 -6 20C-6 16 -3 13 0 10C2 8 8 2 10 \
0C13 -3 16 -6 20 -6C23 -6 26 -3 26 0C26 3 23 6 20 6C16 6 13 3 10 0C8 -2 2 -8 0 -10C-3 -13 \
-6 -16 -6 -20C-6 -23 -3 -26 0 -26C3 -26 6 -23 6 -20C6 -16 3 -13 0 -10C-2 -8 -8 -2 -10 0Z"/></svg>
      {{ brand.name }}
      {% endif %}
    </a>
    {% block intro %}{% endblock %}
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
{% block look %}arrive welcome{% endblock %}
{% block intro %}
    <div class="intro">
      <h1>{{ _("{name} is up and running.", name=brand.name) }}</h1>
      <p>{{ _("This page is yours to replace. Here is where to begin.") }}</p>
    </div>
{% endblock %}
{% block content %}
  <div class="start">
    <section>
      <h2>{{ _("Make it yours") }}</h2>
      <ol class="steps">
        <li>
          <div>
            <h3>{{ _("Change this page") }}</h3>
            <p class="muted">{{ _("Save the file and load the page again.") }}</p>
          </div>
          <code>resources/views/pages/home.html</code>
        </li>
        <li>
          <div>
            <h3>{{ _("Add your first model") }}</h3>
            <p class="muted">{{ _("With a migration, ready to run.") }}</p>
          </div>
          <code>uv run python main.py make:model -m Post</code>
        </li>
        <li>
          <div>
            <h3>{{ _("Run the tests") }}</h3>
            <p class="muted">{{ _("They already pass. Keep it that way.") }}</p>
          </div>
          <code>uv run pytest</code>
        </li>
      </ol>
    </section>
    <section class="card">
      <h2>{{ _("Try a form") }}</h2>
      <p class="muted">{{ _("It posts to your server, which greets you on the next page.") }}</p>
      <form method="post" action="/">
        {{ csrf_field() }}
        {% set problem = error("name") %}
        <label for="name">{{ _("Your name") }}</label>
        <input id="name" name="name" value="{{ old('name') }}" autocomplete="name"\
{% if problem %} aria-invalid="true" aria-describedby="name-error" autofocus{% endif %}>
        {% if problem %}<p class="field-error" id="name-error">{{ problem }}</p>{% endif %}
        <button>{{ _("Say hello") }}</button>
      </form>
    </section>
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
        '    home.assert_see("is up and running.")\n'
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
