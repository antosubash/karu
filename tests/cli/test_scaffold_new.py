"""Round-5 DX regressions for `karu new` (F1 install source/extras, F6 tool config, classroom#7)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from rich.console import Console as RichConsole
from scaffolded_apps import assert_checks_pass

import karu
from karu import App, Brand, Options
from karu.brand import ThemeTokens
from karu.cli import main as cli_main
from karu.config import Env
from karu.console import Console
from karu.console.builtin import standalone_commands
from karu.pwa import PWA
from karu.scaffold import scaffold_app
from karu.scaffold.source import detect_karu_project, resolve_karu_source

KARU_PROJECT = Path(karu.__file__).resolve().parent.parent.parent
KINDS = ("api", "inertia", "ssr")
AUTH_KINDS = ("inertia-auth", "ssr-auth")

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)


def _scaffold(kind: str, dest: Path) -> Path:
    base, _, auth = kind.partition("-")
    return scaffold_app(
        "demo", dest_dir=dest, api=base == "api", ssr=base == "ssr", auth=bool(auth)
    )


def _pyproject(target: Path) -> dict:
    return tomllib.loads((target / "pyproject.toml").read_text(encoding="utf-8"))


async def _new(args: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    con = RichConsole(file=buf, force_terminal=False, no_color=True, width=200)
    code = await Console(console=con, defaults=standalone_commands()).arun(["new", *args])
    return code, buf.getvalue()


def test_detects_the_karu_source_checkout_this_test_runs_from() -> None:
    assert detect_karu_project() == KARU_PROJECT
    assert (KARU_PROJECT / "pyproject.toml").is_file()


@pytest.mark.parametrize("kind", KINDS)
def test_generated_pyproject_points_uv_at_the_local_karu_checkout(
    tmp_path: Path, kind: str
) -> None:
    target = _scaffold(kind, tmp_path)
    data = _pyproject(target)
    assert data["project"]["dependencies"] == ["karu[sqlite,schedule]"]
    source = data["tool"]["uv"]["sources"]["karu"]
    assert source["editable"] is True
    assert (target / source["path"]).resolve() == KARU_PROJECT
    dev = data["dependency-groups"]["dev"]
    assert "karu[testing]" in dev  # Factory needs faker
    assert any(d.startswith("ty") for d in dev)
    # F6: standalone tool config, so checks work inside and outside the monorepo.
    assert data["tool"]["ty"]["environment"]["root"] == ["."]
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == ["."]
    assert "select" in data["tool"]["ruff"]["lint"]
    per_file = data["tool"]["ruff"]["lint"]["per-file-ignores"]
    assert per_file["app/database/factories/**/*.py"] == ["S105", "S106"]


def test_path_source_is_absolute_outside_the_checkout(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    path = _pyproject(target)["tool"]["uv"]["sources"]["karu"]["path"]
    repo_root = KARU_PROJECT.parent.parent
    if not tmp_path.resolve().is_relative_to(repo_root):
        assert Path(path).is_absolute()


def test_source_resolution_modes(tmp_path: Path) -> None:
    assert resolve_karu_source("pypi") is None
    git = resolve_karu_source("git+https://example.com/karu.git@v0.1.0")
    assert git == {
        "git": "https://example.com/karu.git",
        "rev": "v0.1.0",
        "subdirectory": "packages/karu",
    }
    # A checkout root or the package project itself are both accepted as a path.
    repo_root = KARU_PROJECT.parent.parent
    for given in (repo_root, KARU_PROJECT):
        resolved = resolve_karu_source(str(given))
        assert resolved is not None
        assert Path(str(resolved["path"])).resolve() == KARU_PROJECT
    with pytest.raises(ValueError, match="karu"):
        resolve_karu_source(str(tmp_path))


@pytest.mark.parametrize("name", ["karu", "Karu_Contrib", "karu-contrib", "karu--contrib"])
def test_an_app_can_not_have_the_name_of_what_it_installs(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="like a package that it may install"):
        scaffold_app(name, dest_dir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_pypi_source_writes_no_uv_sources(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True, karu_source="pypi")
    assert "sources" not in _pyproject(target)["tool"]["uv"]


def test_db_and_redis_flags_choose_extras_and_env(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True, db="postgres", redis=True)
    assert _pyproject(target)["project"]["dependencies"] == ["karu[postgres,schedule,redis]"]
    env = (target / ".env").read_text(encoding="utf-8")
    assert "DB_URL=postgresql+psycopg://" in env
    assert "REDIS_URL=redis://" in env
    assert "QUEUE_DRIVER=redis\n" in env
    # The worker is a process of its own, so what it shares with the server has to be in Redis too.
    assert "CACHE_DRIVER=redis\n" in env
    assert "BROADCAST_DRIVER=redis\n" in env
    with pytest.raises(ValueError, match="--db"):
        scaffold_app("other", dest_dir=tmp_path, api=True, db="oracle")


def test_without_redis_jobs_run_at_once(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    assert "\nQUEUE_DRIVER=" not in (target / ".env").read_text(encoding="utf-8")
    assert "Jobs run at once" in (target / "README.md").read_text(encoding="utf-8")


async def test_new_prints_working_next_steps(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--api"])
    assert code == 0, out
    assert "uv sync" in out
    assert "main.py migrate" in out
    assert "queue:work" not in out
    assert "uv run pytest" in out
    assert str(KARU_PROJECT) in out  # tells the user where karu is installed from


async def test_new_with_pypi_source_reports_pypi_install(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--api", "--karu-source=pypi"])
    assert code == 0, out
    assert "PyPI" in out
    assert "will fail" not in out


async def test_new_rejects_unknown_options(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--apii"])
    assert code == 2
    assert "--api" in out


async def test_new_adds_the_login_with_auth(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--jinja", "--auth"])
    assert code == 0, out
    assert (tmp_path / "demo/app/handlers/sessions.py").is_file()


async def test_new_refuses_a_login_for_an_api(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--api", "--auth"])
    assert code == 1
    assert "no login pages" in out
    assert not (tmp_path / "demo").exists()


def test_click_new_accepts_source_db_and_redis(tmp_path: Path) -> None:
    res = CliRunner().invoke(
        cli_main,
        ["new", "clicked", "--dir", str(tmp_path), "--api", "--db", "postgres", "--redis",
         "--karu-source", "pypi"],
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert "main.py queue:work" in res.output
    project = _pyproject(tmp_path / "clicked")["project"]
    assert project["dependencies"] == ["karu[postgres,schedule,redis]"]


@pytest.mark.parametrize("kind", KINDS)
def test_env_example_and_readme_name_the_chosen_services(tmp_path: Path, kind: str) -> None:
    target = scaffold_app(
        "my-shop", dest_dir=tmp_path, api=kind == "api", ssr=kind == "ssr", db="postgres",
        redis=True,
    )  # fmt: skip
    example = (target / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "DB_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:5432/my_shop" in example
    assert "REDIS_URL=redis://127.0.0.1:6379/0" in example
    assert "QUEUE_DRIVER=redis" in example
    assert ("OPENAPI_ENABLED=true" in example) == (kind == "api")
    if kind == "api":
        assert any("anyone who can reach them" in line for line in example)
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "queue:work" in readme
    assert "PostgreSQL database named `my_shop`" in readme
    assert "Jobs wait in Redis until `queue:work` runs them" in readme
    assert "Jobs run at once" not in readme
    assert "docs_dir" in readme
    # Tests run on SQLite, which the postgres extra alone does not install.
    assert "karu[sqlite,testing]" in _pyproject(target)["dependency-groups"]["dev"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_sqlite_app_has_its_database_checked_for_readiness(tmp_path: Path, kind: str) -> None:
    target = _scaffold(kind, tmp_path)
    for name in (".env", ".env.example"):
        assert "DB_URL=sqlite+aiosqlite:///storage/karu.db" in (target / name).read_text()


async def test_new_starts_a_git_repository_only_outside_one(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    args = [f"--dir={tmp_path}", "--api"]
    code, out = await _new(["first", *args])
    assert code == 0, out
    assert (tmp_path / "first" / ".git").is_dir()
    code, out = await _new(["plain", *args, "--no-git"])
    assert code == 0, out
    assert not (tmp_path / "plain" / ".git").exists()
    code, out = await _new(["nested", f"--dir={tmp_path / 'first'}", "--api"])
    assert code == 0, out
    assert not (tmp_path / "first" / "nested" / ".git").exists()


@pytest.mark.parametrize("kind", KINDS)
def test_scaffold_has_migrations_registry_and_base_path(tmp_path: Path, kind: str) -> None:
    target = _scaffold(kind, tmp_path)
    init = (target / "app" / "database" / "migrations" / "__init__.py").read_text(encoding="utf-8")
    assert "MIGRATIONS" in init
    bootstrap = (target / "app" / "bootstrap.py").read_text(encoding="utf-8")
    assert "migrations=MIGRATIONS" in bootstrap
    assert "base_path=" in bootstrap
    assert "def create_options(env: Env | None = None)" in bootstrap
    assert "def create_app() -> App:" in bootstrap
    example = (target / ".env.example").read_text(encoding="utf-8")
    assert "database.sqlite3" not in example


@pytest.mark.parametrize("kind", KINDS)
def test_scaffold_uses_the_standard_folders(tmp_path: Path, kind: str) -> None:
    app = _scaffold(kind, tmp_path) / "app"
    route_files = {"api": {"api"}, "ssr": {"web"}, "inertia": {"api", "web"}}[kind]
    for route_file in ("channels", *route_files):
        assert (app / "routes" / f"{route_file}.py").is_file()
    for package in ("commands", "events", "handlers", "jobs", "listeners", "routes"):
        assert (app / package / "__init__.py").is_file(), package
    for package in ("migrations", "seeders", "factories"):
        assert (app / "database" / package / "__init__.py").is_file(), package
        assert not (app / package).exists(), package
    assert (app / "services.py").is_file()


def test_inertia_scaffold_is_wired_for_sessions_csrf_auth_and_errors(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    routes = (target / "app" / "routes" / "web.py").read_text(encoding="utf-8")
    for needle in (
        "EncryptCookies()",
        "StartSession()",
        "ValidateCSRFToken()",
        "render_errors=True",
    ):
        assert needle in routes
    assert "share_request" in (target / "app" / "middleware.py").read_text(encoding="utf-8")
    assert (target / "resources" / "js" / "pages" / "Error.tsx").is_file()
    migrations = (target / "app" / "database" / "migrations" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert "create_users" in migrations
    assert (target / "app" / "models" / "user.py").is_file()
    assert "# demo" in (target / "AGENTS.md").read_text(encoding="utf-8")
    assert (target / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"


@pytest.mark.parametrize(
    ("scheme", "expected"),
    [
        ("light dark", '<source srcset="/dark%20logo.svg" media="(prefers-color-scheme: dark)">'),
        ("dark", '<source srcset="/dark%20logo.svg">'),
        ("light", None),
    ],
)
async def test_ssr_layout_shows_the_brand_logo_for_its_color_scheme(
    tmp_path: Path, scheme: Any, expected: str | None
) -> None:
    target = _scaffold("ssr", tmp_path)
    brand = Brand(
        name="Acme",
        logo="/logo.svg",
        logo_dark="/dark logo.svg",
        tokens=ThemeTokens(color_scheme=scheme),
    )
    views = str(target / "resources" / "views")
    app = App(Options(env=Env({"APP_ENV": "testing"}), views_path=views, brand=brand))
    async with app.scope():
        page = app.views.render("layouts/base", {})
    assert '<img src="/logo.svg" alt="Acme">' in page
    assert "brand-mark" not in page
    if expected is None:
        assert "<source" not in page
    else:
        assert expected in page
    assert (f'data-theme="{scheme}"' in page) == (scheme != "light dark")


@pytest.mark.parametrize(
    ("dark", "expected"),
    [
        ("/dark.svg", '<source srcset="/dark.svg">'),
        (None, '<img src="/logo.svg" alt="Acme" class="on-white">'),
    ],
)
async def test_a_page_with_a_panel_shows_a_logo_that_is_visible_on_it(
    tmp_path: Path, dark: str | None, expected: str
) -> None:
    views = _scaffold("ssr", tmp_path) / "resources" / "views"
    (views / "arrive.html").write_text(
        '{% extends "layouts/base.html" %}{% block look %}arrive{% endblock %}', encoding="utf-8"
    )
    tokens = ThemeTokens(color_scheme="light")
    brand = Brand(name="Acme", logo="/logo.svg", logo_dark=dark, tokens=tokens)
    app = App(Options(env=Env({"APP_ENV": "testing"}), views_path=str(views), brand=brand))
    async with app.scope():
        page = app.views.render("arrive", {})
    assert '<body class="arrive">' in page
    assert expected in page


@pytest.mark.parametrize(("scheme", "mode"), [("light dark", ""), ("dark", "dark")])
def test_inertia_apps_share_the_brands_logo_and_look(
    tmp_path: Path, scheme: str, mode: str
) -> None:
    target = _scaffold("inertia", tmp_path)
    (target / "tests" / "test_brand.py").write_text(
        "from karu.brand import Brand, ThemeTokens\n"
        "from karu.testing import TestClient\n\n\n"
        "async def test_brand(client: TestClient) -> None:\n"
        f"    tokens = ThemeTokens(color_scheme={scheme!r})\n"
        "    client.app.brand = Brand(name='Acme', logo='/logo.svg', tokens=tokens)\n"
        '    page = await client.get("/")\n'
        '    brand = page.inertia_page()["props"]["brand"]\n'
        f'    assert (brand["logo"], brand["mode"]) == ("/logo.svg", {mode!r})\n'
    )
    result = _run([sys.executable, "-m", "pytest", "-q", "tests/test_brand.py"], target)
    assert result.returncode == 0, result.stdout


def test_ssr_apps_answer_unknown_addresses_in_the_visitors_language(tmp_path: Path) -> None:
    target = _scaffold("ssr", tmp_path)
    folder = target / "locales" / "es" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    (folder / "karu.po").write_text('msgid "Not Found"\nmsgstr "No encontrado"\n')
    (target / "tests" / "test_language.py").write_text(
        "from karu.testing import TestClient\n\n\n"
        "async def test_not_found(client: TestClient) -> None:\n"
        '    page = await client.get("/nope", headers={"Accept-Language": "es"})\n'
        "    assert page.status_code == 404\n"
        '    assert "No encontrado" in page.text\n'
    )
    result = _run([sys.executable, "-m", "pytest", "-q", "tests/test_language.py"], target)
    assert result.returncode == 0, result.stdout


def test_inertia_apps_use_the_language_of_the_signed_in_user(tmp_path: Path) -> None:
    target = _scaffold("inertia", tmp_path)
    (target / "locales" / "es" / "LC_MESSAGES").mkdir(parents=True)
    (target / "tests" / "test_language.py").write_text("""
from app.models import User


async def test_preferred_locale(client, monkeypatch):
    async def find_by_id(user_id):
        found = User(name="Ana", email="ana@example.com", password="")
        found.id = user_id
        return found

    monkeypatch.setattr(User, "preferred_locale", "es", raising=False)
    monkeypatch.setattr(client.app.users, "find_by_id", find_by_id)
    client.acting_as(1)
    page = await client.get("/", headers={"Accept-Language": "en"})
    assert page.inertia_page()["props"]["i18n"]["locale"] == "es"
""")
    result = _run([sys.executable, "-m", "pytest", "-q", "tests/test_language.py"], target)
    assert result.returncode == 0, result.stdout


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_", "PYTEST_"))}
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300, check=False
    )


@pytest.mark.parametrize("kind", KINDS + AUTH_KINDS)
def test_generated_app_tests_lint_and_migrate_pass(tmp_path: Path, kind: str) -> None:
    target = _scaffold(kind, tmp_path)
    # Started from another folder: an app must find its own files wherever it is run from.
    pytest_cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:randomly"]
    pytest_cmd += ["-p", "no:cacheprovider", "-c", str(target / "pyproject.toml")]
    tests = _run([*pytest_cmd, str(target / "tests")], tmp_path)
    assert tests.returncode == 0, tests.stdout[-3000:] + tests.stderr[-2000:]
    lint = _run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], target)
    assert lint.returncode == 0, lint.stdout[-3000:]
    fmt = _run([sys.executable, "-m", "ruff", "format", "--check", "--no-cache", "."], target)
    assert fmt.returncode == 0, fmt.stdout[-3000:]
    ty = shutil.which("ty", path=str(Path(sys.executable).parent))
    if ty is not None:
        checked = _run([ty, "check", "--python", sys.executable, "."], target)
        assert checked.returncode == 0, checked.stdout[-3000:]
    migrate = _run([sys.executable, "main.py", "migrate"], target)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert (target / "storage" / "karu.db").is_file()


def test_bundled_template_pyproject_matches_the_renderer() -> None:
    """The template keeps a pyproject (so ruff/ty see its config); scaffolds regenerate it."""
    from karu.scaffold._common import karu_extras, render_pyproject

    bundled = Path(karu.__file__).parent / "_starter_template" / "pyproject.toml"
    expected = render_pyproject(
        "{{app_name}} built with Karu", extras=karu_extras("sqlite", redis=False), sources=""
    )
    assert bundled.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("flag", ["--jinja", "--ssr"])
async def test_the_jinja_app_answers_to_its_old_name_too(flag: str, tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", flag, "--no-git"])

    assert code == 0, out
    assert (tmp_path / "demo" / "resources" / "views").is_dir()
    assert not (tmp_path / "demo" / "package.json").exists()


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"auth": True},
        {"jinja": True},
        {"jinja": True, "auth": True},
        {"api": True},
    ],
    ids=["react", "react-auth", "jinja", "jinja-auth", "api"],
)
def test_every_kind_of_app_passes_its_checks_with_the_admin_panel(
    tmp_path: Path, options: dict[str, bool]
) -> None:
    target = scaffold_app(
        "demo",
        dest_dir=tmp_path,
        admin=True,
        api=options.get("api", False),
        jinja=options.get("jinja", False),
        auth=options.get("auth", False),
    )
    assert "karu-contrib[admin]" in _pyproject(target)["project"]["dependencies"]
    assert "## Admin panel" in (target / "README.md").read_text(encoding="utf-8")
    assert_checks_pass(target)


def test_an_app_without_the_admin_panel_has_no_trace_of_it(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    for path in ("pyproject.toml", "app/bootstrap.py", "app/commands/schedule.py", "README.md"):
        assert "admin" not in (target / path).read_text(encoding="utf-8").lower(), path
    assert not (target / "tests/feature/test_admin.py").exists()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("pypi", None),
        (
            "git+https://example.com/karu@main",
            {
                "git": "https://github.com/antosubash/karu-contrib.git",
            },
        ),
    ],
)
def test_the_admin_panel_comes_from_where_karu_does(
    tmp_path: Path, source: str, expected: dict[str, str] | None
) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, admin=True, karu_source=source)
    sources = _pyproject(target).get("tool", {}).get("uv", {}).get("sources", {})
    assert sources.get("karu-contrib") == expected


def test_a_checkout_without_sibling_contrib_uses_contrib_git_source(tmp_path: Path) -> None:
    checkout = tmp_path / "karu"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text('[project]\nname = "karu"\n', encoding="utf-8")
    target = scaffold_app("demo", dest_dir=tmp_path, admin=True, karu_source=str(checkout))
    sources = _pyproject(target).get("tool", {}).get("uv", {}).get("sources", {})
    assert sources.get("karu-contrib") == {"git": "https://github.com/antosubash/karu-contrib.git"}


async def test_new_says_how_to_let_the_first_admin_in(tmp_path: Path) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", "--admin", "--no-git"])
    assert code == 0, out
    assert "admin:grant you@example.com" in out


async def test_ssr_auth_field_partial_prefers_old_input_over_value(tmp_path: Path) -> None:
    from karu import Routes
    from karu.middleware import MiddlewareStacks
    from karu.routing import Router
    from karu.session import MemorySessionStore, StartSession
    from karu.testing import TestClient
    from karu.view import view
    from karu.web import Request, Response, redirect

    target = _scaffold("ssr-auth", tmp_path)
    views_dir = target / "resources" / "views"
    (views_dir / "edit_probe.html").write_text(
        '{% from "partials/field.html" import field %}'
        '{{ field("title", "Title", value="Original") }}',
        encoding="utf-8",
    )

    def routes(router: Router) -> None:
        async def show(request: Request) -> Response:
            del request
            return view("edit_probe", {})

        async def submit(request: Request) -> Response:
            form = await request.form()
            request.session.flash_input({"title": form.get("title")})
            if not form.get("title"):
                request.session.flash_errors({"title": ["Give it a title."]})
            return redirect("/edit", status=303)

        router.get("/edit", show)
        router.post("/edit", submit)

    store = MemorySessionStore()

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store))

    opts = Options(
        env=Env({"APP_ENV": "testing", "SESSION_SECURE_COOKIE": "false"}),
        views_path=str(views_dir),
        routes=Routes(web=routes),
        middleware=mw,
    )
    async with TestClient(opts) as client:
        with client.as_browser():
            # Initial render uses the model's value.
            initial = await client.get("/edit")
            initial.assert_ok().assert_see('value="Original"')

            # After a failed edit, old input must win over the model's value.
            (await client.post("/edit", data={"title": "Edited"})).assert_redirect("/edit")
            after_edit = await client.get("/edit")
            after_edit.assert_ok().assert_see('value="Edited"')

            # Clearing the field keeps it empty rather than reverting to the original value.
            (await client.post("/edit", data={"title": ""})).assert_redirect("/edit")
            after_clear = await client.get("/edit")
            after_clear.assert_ok().assert_see('value=""')

            # The browser goes to a field with an error, and only then.
            after_clear.assert_see(" autofocus>")
            after_edit.assert_dont_see("autofocus")


@pytest.mark.parametrize("kind", ["ssr", "ssr-auth"])
async def test_ssr_base_layout_renders_flash_status_and_error_once(
    tmp_path: Path, kind: str
) -> None:
    from karu import Routes
    from karu.middleware import MiddlewareStacks
    from karu.routing import Router
    from karu.session import MemorySessionStore, StartSession
    from karu.testing import TestClient
    from karu.view import view
    from karu.web import Request, Response, redirect

    target = _scaffold(kind, tmp_path)
    views_dir = target / "resources" / "views"
    template = "pages/home" if kind == "ssr" else "layouts/auth"

    def routes(router: Router) -> None:
        async def page(request: Request) -> Response:
            del request
            return view(template, {"app_name": "demo"})

        async def trigger(request: Request) -> Response:
            request.session.flash("status", "Profile saved!")
            request.session.flash("error", "Something went wrong.")
            return redirect("/page", status=303)

        router.get("/page", page)
        router.post("/trigger", trigger)
        router.get("/login", page).name("login")
        router.get("/register", page).name("register")

    store = MemorySessionStore()

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store))

    opts = Options(
        env=Env({"APP_ENV": "testing", "SESSION_SECURE_COOKIE": "false"}),
        views_path=str(views_dir),
        routes=Routes(web=routes),
        middleware=mw,
    )
    async with TestClient(opts) as client:
        with client.as_browser():
            (await client.post("/trigger")).assert_redirect("/page")
            rendered = await client.get("/page")
            rendered.assert_ok()
            assert rendered.text.count("Profile saved!") == 1
            assert rendered.text.count("Something went wrong.") == 1
            assert 'role="status"' in rendered.text
            assert 'role="alert"' in rendered.text


async def test_the_ssr_layout_has_one_favicon_with_or_without_a_brands(tmp_path: Path) -> None:
    target = _scaffold("ssr", tmp_path)
    views = str(target / "resources" / "views")

    for brand, expected in (
        (None, 'href="/_karu/icons/icon-'),
        (Brand(name="Acme", favicon="/custom.ico"), 'href="/custom.ico"'),
    ):
        env = Env({"APP_ENV": "testing"})
        app = App(Options(env=env, views_path=views, brand=brand, pwa=PWA()))
        async with app.scope():
            page = app.views.render("layouts/base", {})
        assert page.count('rel="icon"') == 1
        assert expected in page


def test_ssr_auth_dashboard_handler_docstring_mentions_auth_user(tmp_path: Path) -> None:
    ssr_target = _scaffold("ssr-auth", tmp_path / "ssr")
    ssr_dashboard = (ssr_target / "app" / "handlers" / "dashboard.py").read_text(encoding="utf-8")
    assert "auth_user()" in ssr_dashboard
    assert "shared `auth` prop" not in ssr_dashboard

    react_target = _scaffold("inertia-auth", tmp_path / "react")
    react_dashboard = (react_target / "app" / "handlers" / "dashboard.py").read_text(
        encoding="utf-8"
    )
    assert "shared `auth` prop" in react_dashboard


@pytest.mark.parametrize(
    ("kind", "expected", "omitted"),
    [
        ("api", "`api.py`, `channels.py`", "web.py"),
        ("ssr", "`web.py`, `channels.py`", "api.py"),
        ("inertia", "`web.py`, `api.py`, `channels.py`", None),
    ],
)
def test_agents_md_lists_only_existing_route_files_per_kind(
    tmp_path: Path, kind: str, expected: str, omitted: str | None
) -> None:
    target = _scaffold(kind, tmp_path)
    agents = (target / "AGENTS.md").read_text(encoding="utf-8")
    assert f"route files ({expected})" in agents
    if omitted is not None:
        assert omitted not in agents


def test_react_flash_banner_and_datetime_stay_in_sync_with_starter() -> None:
    repo_root = KARU_PROJECT.parent.parent
    template_js = Path(karu.__file__).parent / "_starter_template" / "resources" / "js"
    starter_js = repo_root / "starter" / "resources" / "js"

    flash_template = (template_js / "components" / "FlashBanner.tsx").read_text(encoding="utf-8")
    flash_starter = (starter_js / "components" / "FlashBanner.tsx").read_text(encoding="utf-8")
    assert flash_template == flash_starter
    for needle in (
        "flash.status",
        'role="status"',
        'role="alert"',
        'aria-label={_("Dismiss")}',
        "env(safe-area-inset-bottom)",
        "pointer-events-none",
        "pointer-events-auto",
    ):
        assert needle in flash_template
    assert "top-4" not in flash_template

    dt_template = (template_js / "components" / "DateTime.tsx").read_text(encoding="utf-8")
    dt_starter = (starter_js / "components" / "DateTime.tsx").read_text(encoding="utf-8")
    assert dt_template == dt_starter
    assert "export function DateTime(" in dt_template
    assert "export default DateTime;" in dt_template


@pytest.mark.parametrize(
    ("kind", "admin", "teams"),
    [
        ("inertia", False, False),
        ("ssr", False, False),
        ("inertia-auth", True, True),
        ("ssr-auth", True, True),
        ("api", False, False),
        ("api", True, False),
    ],
)
def test_apps_with_pages_are_installable(
    tmp_path: Path, kind: str, admin: bool, teams: bool
) -> None:
    base, _, auth = kind.partition("-")
    target = scaffold_app(
        "demo",
        dest_dir=tmp_path,
        api=base == "api",
        ssr=base == "ssr",
        auth=bool(auth),
        admin=admin,
        teams=teams,
    )
    bootstrap = (target / "app" / "bootstrap.py").read_text(encoding="utf-8")
    layouts = [target / "resources" / "views" / name for name in ("app.html", "layouts/base.html")]
    heads = [path.read_text(encoding="utf-8") for path in layouts if path.is_file()]
    if base == "api":
        assert "PWA" not in bootstrap
        assert heads == []
        return
    # With a login, the installed app opens where signed-in users work.
    assert ('pwa=PWA(start_url="/dashboard")' if auth else "pwa=PWA()") in bootstrap
    [layout] = heads
    assert layout.count("{{ pwa_head() }}") == 1
    assert 'rel="icon"' not in layout  # pwa_head() writes it
    if base == "inertia":
        assert (target / "resources" / "js" / "hooks" / "usePwa.ts").is_file()


@pytest.mark.parametrize("kind", ["inertia", "ssr"])
def test_a_new_app_answers_the_urls_of_its_public_disk(tmp_path: Path, kind: str) -> None:
    target = _scaffold(kind, tmp_path)
    (target / "tests" / "test_uploads.py").write_text(
        "from karu.testing import TestClient\n\n\n"
        "async def test_public_file(client: TestClient) -> None:\n"
        "    async with client.app.scope():\n"
        '        disk = client.app.storage.disk("public")\n'
        '        await disk.put("photos/a.txt", b"a photo")\n'
        '        url = disk.url("photos/a.txt")\n'
        "    response = await client.get(url)\n"
        "    response.assert_ok()\n"
        '    assert response.text == "a photo"\n'
    )
    result = _run([sys.executable, "-m", "pytest", "-q", "tests/test_uploads.py"], target)
    assert result.returncode == 0, result.stdout


def test_pages_of_an_ssr_app_are_titled_after_the_brand(tmp_path: Path) -> None:
    target = _scaffold("ssr", tmp_path)
    made = _run([sys.executable, "main.py", "make:handler", "Widgets"], target)
    assert made.returncode == 0, made.stdout
    routes = target / "app" / "routes" / "web.py"
    routes.write_text(
        routes.read_text().replace(
            "from app.handlers import home\n", "from app.handlers import home, widgets\n"
        )
        + '\n\ndef _widgets(router: Router) -> None:\n    router.get("/widgets", widgets.index)\n'
    )
    routes.write_text(
        routes.read_text().replace("    del cfg\n", "    del cfg\n    _widgets(router)\n", 1)
    )
    bootstrap = target / "app" / "bootstrap.py"
    bootstrap.write_text(
        bootstrap.read_text()
        .replace("from karu.config", "from karu.brand import Brand\nfrom karu.config")
        .replace("        pwa=PWA(),\n", '        pwa=PWA(),\n        brand=Brand(name="Acme"),\n')
    )
    (target / "tests" / "test_titles.py").write_text(
        "from karu.testing import TestClient\n\n\n"
        "async def test_titles(client: TestClient) -> None:\n"
        '    (await client.get("/")).assert_see("<title>Acme</title>")\n'
        '    (await client.get("/widgets")).assert_see("<title>Widgets — Acme</title>")\n'
    )
    result = _run([sys.executable, "-m", "pytest", "-q", "tests/test_titles.py"], target)
    assert result.returncode == 0, result.stdout


def test_scaffolded_apps_configure_app_name(tmp_path: Path) -> None:
    for name, is_api, is_jinja in (
        ("my-react", False, False),
        ("my-jinja", False, True),
        ("my-api", True, False),
    ):
        target = scaffold_app(name, dest_dir=tmp_path, api=is_api, jinja=is_jinja)
        bootstrap = (target / "app" / "bootstrap.py").read_text(encoding="utf-8")
        assert f'name="{name}"' in bootstrap
        assert "configure=_configure" in bootstrap


def test_uv_sources_use_consistent_path_format_for_karu_and_contrib(tmp_path: Path) -> None:
    org = tmp_path / "org"
    karu_pkg = org / "karu" / "packages" / "karu"
    karu_pkg.mkdir(parents=True)
    (karu_pkg / "pyproject.toml").write_text('[project]\nname = "karu"\n', encoding="utf-8")
    contrib = org / "karu-contrib"
    contrib.mkdir(parents=True)
    (contrib / "pyproject.toml").write_text('[project]\nname = "karu-contrib"\n', encoding="utf-8")

    # Outside the karu checkout (even under the same parent dir): both paths are absolute.
    outside = scaffold_app(
        "outside-app", dest_dir=tmp_path, admin=True, karu_source=str(org / "karu")
    )
    outside_sources = _pyproject(outside)["tool"]["uv"]["sources"]
    assert Path(outside_sources["karu"]["path"]).is_absolute()
    assert Path(outside_sources["karu-contrib"]["path"]).is_absolute()
    assert Path(outside_sources["karu"]["path"]) == karu_pkg.resolve()
    assert Path(outside_sources["karu-contrib"]["path"]) == contrib.resolve()

    # Inside the karu checkout: both paths are relative.
    inside_dir = org / "karu" / "examples"
    inside_dir.mkdir()
    inside = scaffold_app(
        "inside-app", dest_dir=inside_dir, admin=True, karu_source=str(org / "karu")
    )
    inside_sources = _pyproject(inside)["tool"]["uv"]["sources"]
    assert not Path(inside_sources["karu"]["path"]).is_absolute()
    assert not Path(inside_sources["karu-contrib"]["path"]).is_absolute()
    assert (inside / inside_sources["karu"]["path"]).resolve() == karu_pkg.resolve()
    assert (inside / inside_sources["karu-contrib"]["path"]).resolve() == contrib.resolve()
