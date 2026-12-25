"""The version that the release workflow gives to a release."""

from __future__ import annotations

import os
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
    "packages/karu-pages/pyproject.toml",
    "starter/pyproject.toml",
    "packages/karu/src/karu/__init__.py",
)


def _step_program(name: str) -> str:
    """The Python that the step ``name`` of the release workflow runs."""
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    step = workflow.split(f"- name: {name}\n", 1)[1]
    return textwrap.dedent(step.split("python3 -c '\n", 1)[1].split("\n          '\n", 1)[0])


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
    for rel in ("packages/karu-admin/pyproject.toml", "packages/karu-pages/pyproject.toml"):
        manifest = (tmp_path / rel).read_text("utf-8")
        assert f'"karu[db,i18n]=={released}"' in manifest, rel


@pytest.mark.parametrize(
    ("current", "version"), [("0.0.1", "0.0.2"), ("0.0.1", "0.2.2"), ("0.0.0", "")]
)
def test_a_version_that_cannot_be_published_stops_the_release(
    tmp_path: Path, current: str, version: str
) -> None:
    done = _release(tmp_path, current, "custom", version)

    assert done.returncode != 0
    assert not (tmp_path / "output").exists()


def test_karu_is_published_after_its_add_ons_and_a_dry_run_publishes_nothing() -> None:
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    jobs = yaml.safe_load(workflow)["jobs"]
    add_ons = {"publish-admin", "publish-pages"}

    assert add_ons < set(jobs["publish-pypi"]["needs"])
    for name in (*add_ons, "publish-pypi"):
        assert "!inputs.dry_run" in jobs[name]["if"], name
