"""Pure-Python Jinja2 SSR template files for `karu new --ssr`."""

from __future__ import annotations

from karu.scaffold._common import GITIGNORE, MAIN_PY, MIGRATIONS_INIT, TESTS_CONFTEST

__all__ = ["SSR_TEMPLATE_FILES"]

SSR_TEMPLATE_FILES: dict[str, str] = {
    ".env.example": (
        "APP_NAME={{app_name}}\n"
        "APP_ENV=local\n"
        "APP_DEBUG=true\n"
        "APP_URL=http://localhost:8000\n"
        "APP_KEY=\n"
        "# DB_URL=sqlite+aiosqlite:///storage/karu.db  # default; relative to the app root\n"
        "# CACHE_DRIVER=file\n"
        "# CACHE_PATH=storage/cache\n"
        "# SESSION_DRIVER=file\n"
        "# SESSION_FILES_PATH=storage/sessions\n"
        "SESSION_SECURE_COOKIE=false\n"
        "# TRUSTED_PROXIES=  # fail-closed; set proxy IPs/CIDRs (e.g. 127.0.0.1,::1)\n"
        "# S3_FORCE_PATH_STYLE=true  # required for MinIO/RustFS path-style endpoints\n"
        "# MAIL_MAILER=log\n"
        "# MAIL_HOST=127.0.0.1\n"
        "# MAIL_PORT=587\n"
        "# MAIL_START_TLS=false  # local Mailpit/SMTP catchers (default: true)\n"
        "# MAIL_FROM_ADDRESS=noreply@example.com\n"
        "# MAIL_FROM_NAME={{app_name}}\n"
    ),
    ".gitignore": GITIGNORE,
    "README.md": (
        "# {{app_name}}\n\n"
        "Classic Jinja2 SSR app built with Karu (pure Python, no Node/Vite).\n\n"
        "## Quickstart\n\n"
        "```bash\n"
        "uv sync\n"
        "uv run python main.py migrate\n"
        "uv run python main.py serve --reload\n"
        "uv run pytest\n"
        "```\n"
    ),
    "main.py": MAIN_PY,
    "app/database/migrations/__init__.py": MIGRATIONS_INIT,
    "app/__init__.py": '"""{{app_name}} Jinja2 SSR package."""\n',
    "app/bootstrap.py": (
        '"""Application wiring for the {{app_name}} Jinja2 SSR app."""\n\n'
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n"
        "from karu import App, Options, Registrar, Routes\n"
        "from karu.config import Config, Env\n"
        "from karu.head import HeadConfig\n"
        "from karu.i18n import SetLocale\n"
        "from karu.middleware import MiddlewareStacks\n"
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
        "def _configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:\n"
        "    del cfg\n"
        "    # The browser's language, also for a 404 or 405; then the visitor's own choice.\n"
        "    stacks.global_.append(SetLocale())\n"
        "    stacks.web.append("
        "EncryptCookies(), StartSession(), SetLocale(), ValidateCSRFToken())\n\n\n"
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
        "        base_path=APP_ROOT,\n"
        '        locales_path=str(APP_ROOT / "locales"),\n'
        "        migrations=MIGRATIONS,\n"
        "        seeders=SEEDERS,\n"
        "        commands=COMMANDS,\n"
        "        schedule=schedule.register,\n"
        "        listeners=LISTENERS,\n"
        "        jobs=JOBS,\n"
        "        routes=Routes(web=web.register, bare=web.register_bare),\n"
        "        register=register,\n"
        "        middleware=_configure_middleware,\n"
        "        head=lambda cfg: HeadConfig(site_name=cfg.app.name),\n"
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
        "from karu.web import public_asset_handler\n\n"
        "from app.handlers import home\n\n"
        '_PUBLIC_ROOT = Path(__file__).resolve().parents[2] / "public"\n\n\n'
        "def register(router: Router, cfg: Config) -> None:\n"
        '    """Register Jinja2 SSR web routes."""\n'
        "    del cfg\n"
        '    router.get("/", home.index).name("home")\n'
        '    router.post("/", home.store).name("home.store")\n\n\n'
        "def register_bare(router: Router, cfg: Config) -> None:\n"
        '    """Register stateless routes outside the session/cookie middleware stack."""\n'
        "    del cfg\n"
        '    router.get("/static/{path:path}", public_asset_handler(_PUBLIC_ROOT))\n'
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
        '    return view("pages/home", {"app_name": "{{app_name}}"})\n\n\n'
        "async def store(request: Request) -> Response:\n"
        '    """Greet the visitor on the next page."""\n'
        "    form = await validate_request(request, GreetingForm)\n"
        "    if (session := current_session()) is not None:\n"
        '        session.flash("status", _("Hello {name}!", name=form.name))\n'
        '    return redirect("/", status=303)\n'
    ),
    "tests/conftest.py": TESTS_CONFTEST,
    "public/css/app.css": (
        "* { box-sizing: border-box; }\n"
        ":root {\n"
        "  color-scheme: var(--karu-color-scheme, light dark);\n"
        "  font: 1rem/1.5 var(--karu-font-sans, system-ui, -apple-system, sans-serif);\n"
        "  background: var(--karu-bg, light-dark(#f8fafc, #0f1419));\n"
        "  color: var(--karu-ink, light-dark(#0f172a, #eef2f7));\n"
        "}\n"
        "body {\n"
        "  margin: 0;\n"
        "  min-height: 100dvh;\n"
        "  padding: max(1.25rem, env(safe-area-inset-top)) "
        "max(1rem, env(safe-area-inset-inline-end)) "
        "max(2rem, env(safe-area-inset-bottom)) "
        "max(1rem, env(safe-area-inset-inline-start));\n"
        "}\n"
        "main { max-width: 44rem; margin: 0 auto; }\n"
        "a { color: var(--karu-accent, light-dark(#1d4ed8, #60a5fa)); }\n"
        "label { display: block; margin-block: .75rem .35rem; font-weight: 500; }\n"
        "input, textarea, select {\n"
        "  display: block; width: 100%; min-height: 2.75rem; margin-block-start: .35rem;\n"
        "  padding: .6rem .75rem; font: inherit; font-size: max(1rem, 16px);\n"
        "  color: inherit; background: var(--karu-surface, light-dark(#ffffff, #171d24));\n"
        "  border: 1px solid var(--karu-border, light-dark(#dce3ec, #2b3544));\n"
        "  border-radius: var(--karu-radius, .5rem);\n"
        "}\n"
        "button {\n"
        "  display: inline-flex; align-items: center; justify-content: center;\n"
        "  min-height: 2.75rem; margin-block-start: 1rem; padding: .6rem 1.2rem;\n"
        "  font: inherit; font-weight: 600; cursor: pointer;\n"
        "  color: var(--karu-on-accent, light-dark(#ffffff, #09111f));\n"
        "  background: var(--karu-accent, light-dark(#1d4ed8, #60a5fa));\n"
        "  border: 1px solid transparent; border-radius: var(--karu-radius, .5rem);\n"
        "}\n"
        "@media (min-width: 48rem) { body { padding: 2.5rem 1.5rem; } }\n"
    ),
    "resources/views/layouts/base.html": (
        "<!doctype html>\n"
        '<html lang="{{ locale() }}" dir="{{ text_direction() }}"'
        '{% if theme_mode() %} data-theme="{{ theme_mode() }}"{% endif %}>\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1, '
        'viewport-fit=cover">\n'
        "  {% block head %}"
        "{{ head().title(app_name | default('{{app_name}}')).render() }}"
        "{% endblock %}\n"
        '  <link rel="stylesheet" href="{{ theme_stylesheet() }}">\n'
        '  <link rel="stylesheet" href="/static/css/app.css">\n'
        "</head>\n"
        "<body>\n"
        "  <main>{% block content %}{% endblock %}</main>\n"
        "</body>\n"
        "</html>\n"
    ),
    "resources/views/pages/home.html": (
        '{% extends "layouts/base.html" %}\n'
        "{% block content %}\n"
        '  <h1>{{ _("Welcome to {name}", name=app_name) }}</h1>\n'
        '  <p>{{ _("Pure-Python Jinja2 SSR powered by Karu.") }}</p>\n'
        "  {% if flash('status') %}<p>{{ flash('status') }}</p>{% endif %}\n"
        "  {% if error('name') %}<p>{{ error('name') }}</p>{% endif %}\n"
        '  <form method="post" action="/">\n'
        "    {{ csrf_field() }}\n"
        '    <label>{{ _("Your name") }} <input name="name" value="{{ old(\'name\') }}"></label>\n'
        '    <button>{{ _("Say hello") }}</button>\n'
        "  </form>\n"
        "{% endblock %}\n"
    ),
    "tests/feature/test_home.py": (
        '"""Feature tests for the {{app_name}} home page."""\n\n'
        "from __future__ import annotations\n\n"
        "from karu.testing import TestClient\n\n\n"
        "async def test_home_renders_a_csrf_protected_form(client: TestClient) -> None:\n"
        '    (await client.get("/up")).assert_ok()\n'
        '    home = await client.get("/", headers={"Accept": "text/html"})\n'
        "    home.assert_ok()\n"
        '    home.assert_see("Welcome to {{app_name}}")\n'
        "    home.assert_see('name=\"_token\"')\n"
        '    home.assert_dont_see(\'name="_token" value=""\')\n\n\n'
        "async def test_the_form_greets_a_visitor(client: TestClient) -> None:\n"
        '    html = {"Accept": "text/html"}\n'
        "    with client.without_csrf():\n"
        '        sent = await client.post("/", data={"name": "Ada"}, headers=html)\n'
        "    sent.assert_status(303)\n"
        '    (await client.get("/", headers=html)).assert_see("Hello Ada!")\n\n\n'
        "async def test_the_form_needs_a_name(client: TestClient) -> None:\n"
        "    with client.without_csrf():\n"
        '        refused = await client.post_json("/", {"name": " "})\n'
        '    refused.assert_validation_errors(["name"])\n'
        "    with client.without_csrf():\n"
        '        await client.post("/", data={"name": ""}, headers={"Accept": "text/html"})\n'
        '    form = await client.get("/", headers={"Accept": "text/html"})\n'
        '    form.assert_see(\'name="name" value=""\')\n\n\n'
        "async def test_stylesheet_is_served(client: TestClient) -> None:\n"
        '    css = await client.get("/static/css/app.css")\n'
        "    css.assert_ok()\n"
        '    assert "text/css" in css.headers.get("content-type", "")\n'
    ),
}
