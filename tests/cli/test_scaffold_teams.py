"""``karu new --auth --teams``: an app where people make teams and invite each other."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from rich.console import Console as RichConsole
from scaffolded_apps import assert_checks_pass, cli, run
from test_scaffold_new import _pyproject

from karu.console import Console
from karu.console.builtin import standalone_commands
from karu.scaffold import scaffold_app

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)


async def _new(args: list[str]) -> tuple[int, str]:
    buffer = io.StringIO()
    console = RichConsole(file=buffer, force_terminal=False, no_color=True, width=200)
    commands = Console(console=console, defaults=standalone_commands())
    code = await commands.arun(["new", *args, "--no-git"])
    return code, buffer.getvalue()


def _read(target: Path, path: str) -> str:
    return (target / path).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("jinja", "admin", "db", "redis"),
    [
        (False, False, "sqlite", False),
        (True, False, "sqlite", False),
        (False, True, "sqlite", False),
        (True, True, "postgres", True),
    ],
    ids=["react", "jinja", "react-admin", "jinja-admin-postgres-redis"],
)
def test_an_app_with_teams_passes_its_checks_and_migrates(
    tmp_path: Path, jinja: bool, admin: bool, db: str, redis: bool
) -> None:
    target = scaffold_app(
        "demo",
        dest_dir=tmp_path,
        jinja=jinja,
        auth=True,
        teams=True,
        admin=admin,
        db=db,
        redis=redis,
    )

    deps = _pyproject(target)["project"]["dependencies"]
    assert any(dep.startswith("karu-contrib[") and "teams" in dep for dep in deps)
    bootstrap = _read(target, "app/bootstrap.py")
    assert "TeamsPackage(roles=APP_ROLES, team_roles=TEAM_ROLES)" in bootstrap
    assert ("pages=teams_pages()" in bootstrap) is admin
    assert ("can_operate=can(OPERATE_APP)" in bootstrap) is admin
    assert 'OPERATE_APP = "app:operate"' in _read(target, "app/roles.py")
    assert '"teams:prune-invitations").daily()' in _read(target, "app/commands/schedule.py")
    readme = _read(target, "README.md")
    assert "## Teams" in readme
    assert ("teams:grant you@example.com operator" in readme) is admin
    link = (
        "resources/views/partials/account_menu.html"
        if jinja
        else "resources/js/components/AccountMenu.tsx"
    )
    assert '_("Teams")' in _read(target, link)
    assert_checks_pass(target)

    if db == "sqlite":
        migrated = cli(target, "migrate")
        assert migrated.returncode == 0, migrated.stdout + migrated.stderr
        assert "teams_0003_create_invitations" in migrated.stdout


def test_a_team_gets_records_of_its_own_as_the_readme_says(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, jinja=True, auth=True, teams=True)
    made = cli(target, "make:model", "Project", "name:string", "--team", "-m", "-f")
    assert made.returncode == 0, made.stdout + made.stderr
    unmigrated = cli(target, "make:model", "Label", "--team", "--dir=spare")
    assert 't.ulid("team_id")' in unmigrated.stdout
    refused = cli(target, "make:model", "Task", "team:string", "--team")
    assert refused.returncode == 1

    def change(path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        assert text.count(old) == 1, (path, old)
        path.write_text(text.replace(old, new), encoding="utf-8")

    model = (target / "app" / "models" / "project.py").read_text(encoding="utf-8")
    assert "class Project(TeamOwned, orm.Timestamps, Base):" in model
    factory = (target / "app" / "database" / "factories" / "project_factory.py").read_text(
        encoding="utf-8"
    )
    assert "async with as_team(team.id):" in factory
    assert "team_id=team.id" in factory
    # As generated: lint and format pass before anything is added.
    for check in (["check", "."], ["format", "--check", "."]):
        done = run([sys.executable, "-m", "ruff", *check], target)
        assert done.returncode == 0, done.stdout
    # The test that tests/test_standards.py shows in a comment.
    standards = target / "tests" / "test_standards.py"
    lines = standards.read_text(encoding="utf-8").splitlines()
    shown = "\n".join(line[6:] for line in lines if line == "#" or line.startswith("#     "))
    imports, test = shown.strip().split("\n\ndef ")
    ours = "from karu.testing.contracts import contract_app_structure\n"
    change(standards, ours, f"{ours}{imports}\n")
    with standards.open("a", encoding="utf-8") as file:
        file.write(f"\n\ndef {test}\n")
    # As a developer would, to sort what was added.
    ruff = [sys.executable, "-m", "ruff"]
    for command in ([*ruff, "check", "--fix", "."], [*ruff, "format", "."]):
        run(command, target)

    assert_checks_pass(target)
    migrated = cli(target, "migrate")
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr


@pytest.mark.parametrize(
    ("options", "why"),
    [
        (["--teams"], "--teams needs --auth"),
        (["--jinja", "--teams"], "--teams needs --auth"),
        (["--api", "--teams"], "invitations need pages"),
        (["--api", "--auth", "--teams"], "invitations need pages"),
    ],
)
async def test_new_refuses_teams_where_they_cannot_work(
    tmp_path: Path, options: list[str], why: str
) -> None:
    code, out = await _new(["demo", f"--dir={tmp_path}", *options])

    assert code == 1
    assert why in out
    assert not (tmp_path / "demo").exists()


@pytest.mark.parametrize("admin", [False, True])
async def test_new_says_what_to_do_about_teams(tmp_path: Path, admin: bool) -> None:
    options = ["--auth", "--teams", *(["--admin"] if admin else [])]
    code, out = await _new(["demo", f"--dir={tmp_path}", *options])

    assert code == 0, out
    assert "Users make teams at /teams" in out
    # An account has to exist before it gets a role, and admin:grant makes it.
    assert ("teams:grant you@example.com operator" in out) is admin


def test_an_app_without_teams_has_no_trace_of_them(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, auth=True, admin=True)

    for path in (
        "pyproject.toml",
        "app/bootstrap.py",
        "app/commands/schedule.py",
        "resources/js/components/AccountMenu.tsx",
        "README.md",
    ):
        assert "teams" not in _read(target, path).lower(), path
    assert not (target / "app" / "roles.py").exists()
    assert not (target / "tests" / "feature" / "test_teams.py").exists()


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
def test_the_teams_package_comes_from_where_karu_does(
    tmp_path: Path, source: str, expected: dict[str, str] | None
) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, auth=True, teams=True, karu_source=source)

    sources = _pyproject(target).get("tool", {}).get("uv", {}).get("sources", {})
    assert sources.get("karu-contrib") == expected
