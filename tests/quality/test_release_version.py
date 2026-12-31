"""The version and changelog section that the release workflow gives to a release."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONED = (
    "pyproject.toml",
    "packages/karu/pyproject.toml",
    "packages/karu-admin/pyproject.toml",
    "packages/karu-content/pyproject.toml",
    "packages/karu-monitor/pyproject.toml",
    "packages/karu-pages/pyproject.toml",
    "packages/karu-teams/pyproject.toml",
    "starter/pyproject.toml",
    "packages/karu/src/karu/__init__.py",
)


def _step_program(name: str) -> str:
    """The Python that the step ``name`` of the release workflow runs."""
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    step = workflow.split(f"- name: {name}\n", 1)[1]
    return textwrap.dedent(
        re.split(r"python3? -c '\n", step, maxsplit=1)[1].split("\n          '\n", 1)[0]
    )


def _release(
    root: Path, current: str, bump: str, version: str = ""
) -> subprocess.CompletedProcess[str]:
    for rel in VERSIONED:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, target)
        repo = tomllib.loads((REPO_ROOT / "packages/karu/pyproject.toml").read_text("utf-8"))
        now = repo["project"]["version"]
        text = target.read_text("utf-8")
        for before in (f'version = "{now}"', f'__version__ = "{now}"', f"=={now}"):
            text = text.replace(before, before.replace(now, current))
        target.write_text(text, encoding="utf-8")
    env = os.environ | {
        "EVENT_NAME": "workflow_dispatch",
        "DRY_RUN": "true",
        "INPUT_BUMP": bump,
        "INPUT_VERSION": version,
        "GITHUB_OUTPUT": str(root / "output"),
    }
    return subprocess.run(  # noqa: S603 - the workflow's own program
        [sys.executable, "-c", _step_program("Resolve and bump version")],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("current", "bump", "released"),
    [
        ("0.0.0", "patch", "0.0.1"),
        ("0.0.1", "patch", "0.0.3"),  # 0.0.2 was published before
        ("0.0.3", "patch", "0.0.4"),
        ("0.0.3", "minor", "0.1.1"),  # and so was 0.1.0
        ("0.2.0", "patch", "0.2.3"),  # and 0.2.1 and 0.2.2
    ],
)
def test_bump_skips_published_numbers(
    tmp_path: Path, current: str, bump: str, released: str
) -> None:
    done = _release(tmp_path, current, bump)

    assert done.returncode == 0, done.stdout + done.stderr
    assert f"version={released}\n" in (tmp_path / "output").read_text("utf-8")
    for rel in VERSIONED:
        assert released in (tmp_path / rel).read_text("utf-8"), rel
    for package in ("karu-admin", "karu-content", "karu-monitor", "karu-pages", "karu-teams"):
        rel = f"packages/{package}/pyproject.toml"
        manifest = (tmp_path / rel).read_text("utf-8")
        assert f'"karu[db,i18n]=={released}"' in manifest, rel
    content_manifest = (tmp_path / "packages/karu-content/pyproject.toml").read_text("utf-8")
    assert f'"karu-pages=={released}"' in content_manifest


@pytest.mark.parametrize(
    ("current", "version"), [("0.0.1", "0.0.2"), ("0.0.1", "0.2.2"), ("0.0.0", "")]
)
def test_a_version_that_cannot_be_published_stops_the_release(
    tmp_path: Path, current: str, version: str
) -> None:
    done = _release(tmp_path, current, "custom", version)

    assert done.returncode != 0
    assert not (tmp_path / "output").exists()


def test_the_release_build_accepts_the_versions_and_pins_of_this_tree() -> None:
    """A release stops on this check after the version bump, so every change has to pass it."""
    version = tomllib.loads((REPO_ROOT / "packages/karu/pyproject.toml").read_text("utf-8"))
    done = subprocess.run(  # noqa: S603 - the workflow's own program
        [sys.executable, "-c", _step_program("Verify package version consistency")],
        cwd=REPO_ROOT,
        env=os.environ | {"EXPECTED_VERSION": version["project"]["version"]},
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr


def test_karu_is_published_after_its_add_ons_and_a_dry_run_publishes_nothing() -> None:
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    jobs = yaml.safe_load(workflow)["jobs"]
    add_ons = {"publish-admin", "publish-content", "publish-pages", "publish-teams"}

    assert add_ons < set(jobs["publish-pypi"]["needs"])
    for name in (*add_ons, "publish-pypi"):
        assert "!inputs.dry_run" in jobs[name]["if"], name


LINK = "[0.0.3]: https://github.com/antosubash/karu/compare/v0.0.1...v0.0.3\n"
OLDER = f"## [0.0.3] - 2026-12-25\n\n- Old.\n\n{LINK}"


def _name_release(
    root: Path, changelog: str, event: str, dry_run: str = "false"
) -> subprocess.CompletedProcess[str]:
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return subprocess.run(  # noqa: S603 - the workflow's own program
        [sys.executable, "-c", _step_program("Name the release in CHANGELOG.md")],
        cwd=root,
        env=os.environ | {"EVENT_NAME": event, "VERSION": "0.0.4", "DRY_RUN": dry_run},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_release_moves_unreleased_changes_under_its_number(tmp_path: Path) -> None:
    done = _name_release(tmp_path, f"## [Unreleased]\n\n- New.\n\n{OLDER}", "workflow_dispatch")

    assert done.returncode == 0, done.stderr
    changelog = (tmp_path / "CHANGELOG.md").read_text("utf-8")
    assert re.match(
        r"## \[Unreleased\]\n\n## \[0\.0\.4\] - \d{4}-\d{2}-\d{2}\n\n- New\.\n\n## \[0\.0\.3\]",
        changelog,
    ), changelog
    assert (
        f"[0.0.4]: https://github.com/antosubash/karu/compare/v0.0.3...v0.0.4\n{LINK}" in changelog
    )


@pytest.mark.parametrize("event", ["workflow_dispatch", "push"])
def test_a_section_written_by_hand_is_left_alone(tmp_path: Path, event: str) -> None:
    changelog = f"## [Unreleased]\n\n## [0.0.4] - 2026-12-26\n\n- New.\n\n{OLDER}"

    done = _name_release(tmp_path, changelog, event)

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "CHANGELOG.md").read_text("utf-8") == changelog


@pytest.mark.parametrize(
    ("changelog", "event"),
    [
        (f"## [Unreleased]\n\n{OLDER}", "workflow_dispatch"),
        (f"## [Unreleased]\n\n{LINK}", "workflow_dispatch"),
        (f"## [Unreleased]\n\n## [0.0.4] - 2026-12-26\n\n{OLDER}", "workflow_dispatch"),
        (f"## [Unreleased]\n\n- New.\n\n{OLDER}", "push"),
    ],
)
def test_a_release_without_notes_stops(tmp_path: Path, changelog: str, event: str) -> None:
    done = _name_release(tmp_path, changelog, event)

    assert done.returncode != 0
    assert (tmp_path / "CHANGELOG.md").read_text("utf-8") == changelog


def test_a_dry_run_right_after_a_release_goes_on(tmp_path: Path) -> None:
    done = _name_release(
        tmp_path, f"## [Unreleased]\n\n{OLDER}", "workflow_dispatch", dry_run="true"
    )

    assert done.returncode == 0, done.stderr
    assert "::warning::" in done.stdout
