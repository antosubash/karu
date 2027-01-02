"""Tests for Phase 4 Slice 4-3: React+Inertia v3 starter frontend and wheel-bundled `karu new`."""

from __future__ import annotations

import base64
import io
import json
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console as RichConsole

from app.bootstrap import create_options
from karu.cli import main as cli_main
from karu.config import read_testing_env
from karu.console.builtin import standalone_commands
from karu.console.runner import Console
from karu.crypt import generate_key
from karu.docs import list_docs
from karu.scaffold import scaffold_app
from karu.testing import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
STARTER_ROOT = REPO_ROOT / "starter"
MANIFEST_PATH = STARTER_ROOT / "public" / "build" / "manifest.json"


def _starter_opts(db_file: Path):
    import dataclasses

    opts = create_options(
        env=read_testing_env(
            {
                "APP_KEY": generate_key(),
                "DB_URL": f"sqlite+aiosqlite:///{db_file}",
                "SESSION_SECURE_COOKIE": "false",
            }
        )
    )
    prev = opts.configure

    def _configure(cfg, env):
        updated = prev(cfg, env) if prev is not None else None
        base = updated if updated is not None else cfg
        return dataclasses.replace(base, app=dataclasses.replace(base.app, name="Karu Starter"))

    return dataclasses.replace(opts, configure=_configure)


def _is_valid_app_key(raw: str | None) -> bool:
    if raw is None or not raw.startswith("base64:"):
        return False
    return len(base64.b64decode(raw.removeprefix("base64:"))) == 32


def _read_env_value(env_path: Path, key: str) -> str | None:
    prefix = f"{key}="
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :]
    return None


def test_starter_vite_manifest_contains_js_and_css() -> None:
    assert MANIFEST_PATH.is_file(), f"Missing Vite manifest at {MANIFEST_PATH}"
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert "resources/js/app.tsx" in manifest
    entry = manifest["resources/js/app.tsx"]
    js_rel = entry["file"]
    css_rels = entry.get("css", [])
    assert js_rel.endswith(".js")
    assert len(css_rels) >= 1 and css_rels[0].endswith(".css")
    assert (STARTER_ROOT / "public" / "build" / js_rel).is_file()
    assert (STARTER_ROOT / "public" / "build" / css_rels[0]).is_file()


def test_starter_and_template_ssr_type_create_inertia_app_with_page_props() -> None:
    starter_ssr = (STARTER_ROOT / "resources" / "js" / "ssr.tsx").read_text(encoding="utf-8")
    template_ssr = (
        REPO_ROOT / "packages/karu/src/karu/_starter_template/resources/js/ssr.tsx"
    ).read_text(encoding="utf-8")
    assert starter_ssr == template_ssr
    assert 'import type { PageProps } from "@inertiajs/core";' in starter_ssr
    assert "createInertiaApp<PageProps>(inertiaOptions)" in starter_ssr


async def test_starter_inertia_welcome_and_build_assets(tmp_path: Path) -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entry = manifest["resources/js/app.tsx"]
    js_url = f"/build/{entry['file']}"
    css_url = f"/build/{entry['css'][0]}"

    async with TestClient(_starter_opts(tmp_path / "starter_assets.db")) as client:
        assert (await client.command().run("migrate")).exit_code == 0
        home = await client.get("/")
        home.assert_ok()
        assert '<script data-page="app" type="application/json">' in home.text
        assert js_url in home.text
        assert css_url in home.text
        home.assert_inertia("Welcome").where("app_name", "Karu Starter").where("app_env", "testing")

        js_resp = await client.get(js_url)
        js_resp.assert_ok()
        assert "javascript" in js_resp.headers.get("content-type", "")
        assert js_resp.headers.get("x-content-type-options") == "nosniff"
        assert "immutable" in js_resp.headers.get("cache-control", "")

        css_resp = await client.get(css_url)
        css_resp.assert_ok()
        assert "text/css" in css_resp.headers.get("content-type", "")
        assert css_resp.headers.get("x-content-type-options") == "nosniff"

        # Path traversal attempts must be refused with 404.
        (await client.get("/build/../app/routes/web.py")).assert_status(404)
        (await client.get("/build/does-not-exist.js")).assert_status(404)


async def test_starter_inertia_notes_csrf_validation_flash_and_404(tmp_path: Path) -> None:
    async with TestClient(_starter_opts(tmp_path / "starter_notes.db")) as client:
        mig_res = await client.command().run("migrate")
        assert mig_res.exit_code == 0

        version = client.app.inertia.version()
        assert version

        # Inertia XHR visit to /notes returns the JSON component; the CSRF token is in a cookie.
        notes_xhr = await client.get(
            "/notes",
            headers={"X-Inertia": "true", "X-Inertia-Version": version},
        )
        notes_xhr.assert_ok()
        assert notes_xhr.headers.get("x-inertia") == "true"
        notes_page = notes_xhr.assert_inertia("Notes").page
        assert "csrf_token" not in notes_page["props"]
        csrf_token = client.cookies["XSRF-TOKEN"]

        # POST /notes without CSRF token redirects 303 back to /notes with a flashed error so the
        # form keeps its typed input and refreshes the CSRF cookie.
        bad_csrf = await client.post(
            "/notes",
            headers={"X-Inertia": "true", "X-Inertia-Version": version},
            json={"title": "Blocked", "body": "No token"},
            follow_redirects=False,
        )
        bad_csrf.assert_status(303)
        assert bad_csrf.headers.get("x-csrf-error") == "token-mismatch"
        assert bad_csrf.headers["location"].endswith("/notes")
        after_csrf = await client.get(
            "/notes",
            headers={"X-Inertia": "true", "X-Inertia-Version": version},
        )
        csrf_page = after_csrf.assert_ok().assert_inertia("Notes")
        csrf_page.flash("error", "This page expired. Please try again.")
        assert csrf_page.props["errors"] == {"_csrf": ["This page expired. Please try again."]}
        csrf_token = client.cookies["XSRF-TOKEN"]

        # Invalid empty title flashes validation error and redirects 303 back to /notes.
        invalid_post = await client.post(
            "/notes",
            headers={
                "X-XSRF-TOKEN": csrf_token,
                "X-Inertia": "true",
                "X-Inertia-Version": version,
                "Referer": "http://localhost/notes",
            },
            json={"title": "   ", "body": "Missing title"},
            follow_redirects=False,
        )
        invalid_post.assert_status(303)
        after_invalid = await client.get(
            "/notes",
            headers={"X-Inertia": "true", "X-Inertia-Version": version},
        )
        after_invalid.assert_ok()
        errors_prop = after_invalid.assert_inertia("Notes").props["errors"]
        assert "title" in errors_prop and len(errors_prop["title"]) >= 1

        # Valid POST /notes persists note, flashes status, and redirects 303 to /notes.
        valid_post = await client.post(
            "/notes",
            headers={
                "X-XSRF-TOKEN": csrf_token,
                "X-Inertia": "true",
                "X-Inertia-Version": version,
            },
            json={"title": "Inertia v3 works", "body": "Persisted note body"},
            follow_redirects=False,
        )
        valid_post.assert_status(303)
        assert valid_post.headers.get("location") == "/notes"

        after_valid = await client.get(
            "/notes",
            headers={"X-Inertia": "true", "X-Inertia-Version": version},
        )
        after_valid.assert_ok()
        inertia_after = after_valid.assert_inertia("Notes")
        inertia_after.flash("status", "Note saved.")
        saved_notes = inertia_after.props["notes"]
        assert any(n["title"] == "Inertia v3 works" for n in saved_notes)

        # Unmatched web path renders 404 Inertia Error page; unmatched API path returns JSON 404.
        missing_web = await client.get("/does-not-exist")
        missing_web.assert_status(404)
        missing_web.assert_inertia("Error").where("status", 404)

        missing_api = await client.get("/api/does-not-exist")
        missing_api.assert_status(404)
        assert missing_api.json() == {"message": "Not Found"}


def test_scaffold_app_validation_and_env_mode(tmp_path: Path) -> None:
    for bad in ("../evil", ".hidden", "a/b", "", "1bad", "a" * 65, "/abs"):
        with pytest.raises(ValueError):
            scaffold_app(bad, dest_dir=tmp_path)

    target = scaffold_app("my-demo", dest_dir=tmp_path)
    assert target == (tmp_path / "my-demo").resolve()
    assert (target / "main.py").is_file()
    assert (target / "app" / "bootstrap.py").is_file()
    assert (target / "resources" / "views" / "app.html").is_file()
    assert (target / "package.json").is_file()
    assert (target / ".env.example").is_file()
    assert (target / ".gitignore").is_file()
    assert "{{app_name}}" not in (target / "pyproject.toml").read_text(encoding="utf-8")
    assert "my_demo" in (target / "pyproject.toml").read_text(encoding="utf-8")

    env_path = target / ".env"
    assert env_path.is_file()
    mode = stat.S_IMODE(env_path.stat().st_mode)
    assert mode == 0o600
    app_key = _read_env_value(env_path, "APP_KEY")
    assert _is_valid_app_key(app_key)

    # Refuse non-empty directory unless force=True.
    with pytest.raises(FileExistsError):
        scaffold_app("my-demo", dest_dir=tmp_path)

    scaffold_app("my-demo", dest_dir=tmp_path, force=True)
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600


async def test_new_command_console(tmp_path: Path) -> None:
    buf = io.StringIO()
    rich_con = RichConsole(file=buf, force_terminal=False, no_color=True)
    runner = Console(console=rich_con, defaults=standalone_commands())

    assert await runner.arun(["new", "../escape", f"--dir={tmp_path}"]) == 1
    assert await runner.arun(["new", "console-app", f"--dir={tmp_path}"]) == 0
    assert (tmp_path / "console-app" / ".env").is_file()
    assert await runner.arun(["new", "console-app", f"--dir={tmp_path}"]) == 1


def test_new_command_click_cli(tmp_path: Path) -> None:
    cli_runner = CliRunner()
    res = cli_runner.invoke(cli_main, ["new", "click-app", "--dir", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "click-app" / "main.py").is_file()
    assert stat.S_IMODE((tmp_path / "click-app" / ".env").stat().st_mode) == 0o600


@pytest.mark.integration
@pytest.mark.timeout(600)  # builds the wheel and installs it from the network
def test_karu_wheel_bundles_template_and_scaffolds_in_clean_venv(tmp_path: Path) -> None:
    uv_bin = shutil.which("uv")
    assert uv_bin is not None, "uv executable not found on PATH"
    dist_dir = tmp_path / "dist"
    subprocess.run(  # noqa: S603
        [uv_bin, "build", "--package", "karu", "--wheel", "--out-dir", str(dist_dir)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = list(dist_dir.glob("karu-*.whl"))
    assert len(wheels) == 1
    wheel_path = wheels[0]

    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
    assert "karu/_starter_template/main.py" in names
    assert "karu/_starter_template/resources/views/app.html" in names
    assert "karu/_starter_template/.env.example" in names
    assert "karu/_starter_template/.gitignore" in names
    core_docs = [name for name in list_docs() if "/" not in name]
    bundled_docs = {n for n in names if n.startswith("karu/docs/") and n.endswith(".md")}
    assert bundled_docs == {f"karu/docs/{name}" for name in core_docs}
    bundled_skills = {
        n
        for n in names
        if n.startswith("karu/_starter_template/.agents/skills/") and n.endswith("/SKILL.md")
    }
    assert len(bundled_skills) == 11, f"Expected 11 bundled skills, got {sorted(bundled_skills)}"

    venv_dir = tmp_path / "venv"
    subprocess.run(  # noqa: S603
        [uv_bin, "venv", "--python", sys.executable, str(venv_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    venv_python = venv_dir / "bin" / "python"
    venv_karu = venv_dir / "bin" / "karu"
    subprocess.run(  # noqa: S603
        # The scaffold depends on karu[sqlite] (migrations, users), so install that extra.
        [uv_bin, "pip", "install", "--python", str(venv_python), f"{wheel_path}[sqlite]"],
        check=True,
        capture_output=True,
        text=True,
    )

    subprocess.run(  # noqa: S603
        [
            str(venv_python),
            "-c",
            (
                "import importlib.metadata, karu; from karu.docs import list_docs; "
                "assert importlib.metadata.version('karu') == karu.__version__; "
                f"assert len(list_docs()) == {len(core_docs)}"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    scaffold_res = subprocess.run(  # noqa: S603
        [str(venv_karu), "new", "demo-app"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "demo-app" in scaffold_res.stdout

    demo_dir = tmp_path / "demo-app"
    copied_skills = list((demo_dir / ".agents" / "skills").glob("*/SKILL.md"))
    assert len(copied_skills) == 11, f"Expected 11 copied skills, got {copied_skills}"
    env_path = demo_dir / ".env"
    assert env_path.is_file()
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    app_key = _read_env_value(env_path, "APP_KEY")
    assert _is_valid_app_key(app_key)

    route_res = subprocess.run(  # noqa: S603
        [str(venv_python), str(demo_dir / "main.py"), "route:list"],
        cwd=demo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "home" in route_res.stdout
    assert "api.ping" in route_res.stdout


def test_new_apps_have_the_stylesheet_of_the_starter() -> None:
    # The browser tests only open the starter.
    template = REPO_ROOT / "packages/karu/src/karu/_starter_template"
    path = "resources/css/app.css"
    assert (template / path).read_text("utf-8") == (STARTER_ROOT / path).read_text("utf-8")
