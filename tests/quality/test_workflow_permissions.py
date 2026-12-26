"""What the jobs of the GitHub workflows may do, and how a release reaches the repository."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
RELEASED = (
    "CHANGELOG.md",
    "pyproject.toml",
    "packages/karu/pyproject.toml",
    "starter/pyproject.toml",
    "packages/karu/src/karu/__init__.py",
    "uv.lock",
)


def _workflow(name: str) -> dict[str, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _jobs() -> list[tuple[str, dict[str, Any]]]:
    return [
        (f"{path.name}: {name}", job)
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for name, job in _workflow(path.name)["jobs"].items()
    ]


def test_workflows_only_read_unless_a_job_says_otherwise() -> None:
    for path in WORKFLOWS.glob("*.yml"):
        assert _workflow(path.name)["permissions"] == {"contents": "read"}, path.name


def test_jobs_that_can_write_run_no_code_of_dependencies() -> None:
    writers = [
        (name, job) for name, job in _jobs() if "write" in job.get("permissions", {}).values()
    ]
    actions = ("actions/checkout@", "actions/download-artifact@", "pypa/gh-action-pypi-publish@")

    assert len(writers) == 7
    for name, job in writers:
        for step in job["steps"]:
            assert step.get("uses", actions[0]).startswith(actions), name
            commands = {
                line.split()[0] for line in step.get("run", "").splitlines() if line.strip()
            }
            assert not commands & {"uv", "uvx", "pip", "pnpm", "npm", "npx", "node"}, name


def test_only_the_job_that_pushes_keeps_git_credentials() -> None:
    keeping = [
        name
        for name, job in _jobs()
        for step in job.get("steps", ())
        if step.get("uses", "").startswith("actions/checkout@")
        and step.get("with", {}).get("persist-credentials") is not False
    ]

    assert keeping == ["release.yml: commit"]


def _git(root: Path, *args: str) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    done = subprocess.run(  # noqa: S603 - fixed commands on a temporary repository
        ["git", *identity, *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _run_step(root: Path, job: str, name: str, **env: str) -> subprocess.CompletedProcess[str]:
    steps = _workflow("release.yml")["jobs"][job]["steps"]
    program = next(step["run"] for step in steps if step.get("name") == name)
    return subprocess.run(  # noqa: S603 - the workflow's own program, as GitHub runs it
        ["bash", "-e", "-c", program],  # noqa: S607
        cwd=root,
        env=os.environ
        | {"GITHUB_OUTPUT": str(root.parent / "output"), "RUNNER_TEMP": str(root.parent)}
        | env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A bare repository whose ``main`` has the files that a release changes."""
    seed = tmp_path / "seed"
    for rel in RELEASED:
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text("version 1\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "first")
    _git(seed, "push", "-q", str(tmp_path / "origin.git"), "main")
    return tmp_path / "origin.git"


def _clone(origin: Path, name: str) -> Path:
    _git(origin.parent, "clone", "-q", str(origin), name)
    return origin.parent / name


def _output(root: Path) -> dict[str, str]:
    lines = (root.parent / "output").read_text("utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_only_a_tag_on_main_is_released(origin: Path) -> None:
    clone = _clone(origin, "prepare")
    step = "Refuse a tag whose commit is not on main"
    assert _run_step(clone, "prepare", step).returncode == 0

    _git(clone, "checkout", "-q", "-b", "side")
    _git(clone, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    refused = _run_step(clone, "prepare", step)

    assert refused.returncode != 0
    assert "not on main" in refused.stdout


def test_the_tested_version_bump_is_the_one_that_is_pushed(origin: Path) -> None:
    prepare, build, commit = (_clone(origin, name) for name in ("prepare", "build", "commit"))
    for rel in RELEASED:
        (prepare / rel).write_text("version 2\n\N{TAMIL LETTER KA}\n", encoding="utf-8")
    passed = _run_step(prepare, "prepare", "Pass the changes to the other jobs")
    assert passed.returncode == 0, passed.stderr
    patch = _output(prepare)["patch"]

    applied = _run_step(build, "build", "Apply the version bump", PATCH=patch)
    pushed = _run_step(
        commit,
        "commit",
        "Commit and push version bump",
        PATCH=patch,
        TAG_NAME="v2",
        REF_NAME="main",
    )

    assert applied.returncode == 0, applied.stderr
    assert pushed.returncode == 0, pushed.stderr
    for rel in RELEASED:
        assert (build / rel).read_bytes() == (prepare / rel).read_bytes(), rel
        assert _git(origin, "show", f"main:{rel}") == (prepare / rel).read_text("utf-8").strip()
    assert _git(origin, "log", "-1", "--format=%s", "main") == "chore(release): v2"
    assert _output(commit)["release_sha"] == _git(origin, "rev-parse", "main")


def test_a_release_without_changes_pushes_nothing(origin: Path) -> None:
    before = _git(origin, "rev-parse", "main")
    prepare, commit = _clone(origin, "prepare"), _clone(origin, "commit")
    _run_step(prepare, "prepare", "Pass the changes to the other jobs")

    done = _run_step(
        commit,
        "commit",
        "Commit and push version bump",
        PATCH=_output(prepare)["patch"],
        TAG_NAME="v1",
        REF_NAME="v1",
    )

    assert done.returncode == 0, done.stderr
    assert _output(commit)["release_sha"] == before
    assert _git(origin, "rev-parse", "main") == before
    assert _git(origin, "tag") == ""
