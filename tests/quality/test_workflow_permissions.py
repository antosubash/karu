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

    assert len(writers) == 3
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


def _commit_bump(clone: Path, patch: str, **env: str) -> subprocess.CompletedProcess[str]:
    step = "Commit and push version bump"
    return _run_step(clone, "commit", step, PATCH=patch, TAG_NAME="v2", REF_NAME="main", **env)


def _shallow_clone(origin: Path, name: str) -> Path:
    """A checkout like the one that every attempt of a run starts from."""
    _git(origin.parent, "clone", "-q", "--depth", "1", origin.as_uri(), name)
    return origin.parent / name


def _release_patch(origin: Path) -> str:
    prepare = _clone(origin, "prepare")
    for rel in RELEASED:
        (prepare / rel).write_text("version 2\n", encoding="utf-8")
    _run_step(prepare, "prepare", "Pass the changes to the other jobs")
    return _output(prepare)["patch"]


@pytest.mark.parametrize("main_moved", [False, True])
def test_a_rerun_takes_the_release_commit_that_was_pushed(origin: Path, main_moved: bool) -> None:
    patch = _release_patch(origin)
    first, rerun = _shallow_clone(origin, "first"), _shallow_clone(origin, "rerun")
    # A rerun comes later. Two commits of the same second would be the same commit.
    earlier = _commit_bump(first, patch, GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    assert earlier.returncode == 0, earlier.stderr
    pushed = _git(origin, "rev-parse", "main")
    if main_moved:
        _git(first, "commit", "-q", "--allow-empty", "-m", "chore(release): v2")
        _git(first, "push", "-q", "origin", "HEAD:main")
    head = _git(origin, "rev-parse", "main")
    (origin.parent / "output").unlink()

    done = _commit_bump(rerun, patch)

    assert done.returncode == 0, done.stderr
    assert _output(rerun)["release_sha"] == pushed
    assert _git(origin, "rev-parse", "main") == head


def test_a_release_is_not_pushed_onto_commits_that_were_not_built(origin: Path) -> None:
    patch = _release_patch(origin)
    commit, other = _shallow_clone(origin, "commit"), _clone(origin, "other")
    _git(other, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    _git(other, "push", "-q", "origin", "main")
    head = _git(origin, "rev-parse", "main")

    done = _commit_bump(commit, patch)

    assert done.returncode != 0
    assert "start a new run" in done.stdout
    assert _git(origin, "rev-parse", "main") == head


def test_every_artifact_can_be_uploaded_again() -> None:
    steps = _workflow("release.yml")["jobs"]["build"]["steps"]
    uploads = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]

    assert uploads
    assert all(step["with"]["overwrite"] is True for step in uploads)


FAKE_GH = """#!/usr/bin/env bash
if [ "$2" = upload ]; then echo "$*"; else echo "$1 $2 ${3-}"; fi >> "$GH_CALLS"
case "$*" in
  *isDraft*) [ -n "$GH_DRAFT" ] && echo "$GH_DRAFT" ;;
  *assets*) echo "karu.whl" ;;
  api*) echo "$GH_SHA" ;;
esac
"""


@pytest.mark.parametrize(
    ("draft", "sha", "wrote"),
    [
        ("", "abc", ["release create v2"]),  # no release yet
        ("true", "abc", ["release create v2"]),  # only a draft that a failed attempt left
        ("false", "abc", ["release upload v2 dist/karu.tar.gz"]),  # published, one file missing
        ("false", "other", []),  # published from another commit
    ],
)
def test_a_rerun_does_not_release_twice(
    tmp_path: Path, draft: str, sha: str, wrote: list[str]
) -> None:
    root = tmp_path / "release"
    (root / "dist").mkdir(parents=True)
    (root / "dist/karu.whl").touch()
    (root / "dist/karu.tar.gz").touch()
    (root / "release-notes.md").write_text("Notes.\n", encoding="utf-8")
    (tmp_path / "gh").write_text(FAKE_GH, encoding="utf-8")
    (tmp_path / "gh").chmod(0o755)

    done = _run_step(
        root,
        "github-release",
        "Create GitHub Release",
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        GH_CALLS=str(tmp_path / "calls"),
        GH_DRAFT=draft,
        GH_SHA=sha,
        TAG_NAME="v2",
        RELEASE_SHA="abc",
    )

    calls = (tmp_path / "calls").read_text("utf-8").splitlines()
    assert [c for c in calls if c.startswith(("release create", "release upload"))] == wrote
    assert (done.returncode == 0) is (sha == "abc"), done.stdout + done.stderr
