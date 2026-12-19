"""Tests for Phase 8 bundled docs, starter agent skills, and v0.1.0 metadata."""

from __future__ import annotations

from pathlib import Path

import pytest

import karu
from karu.docs import docs_dir, list_docs, read_doc

REPO_ROOT = Path(__file__).resolve().parent.parent
STARTER_SKILLS_DIR = REPO_ROOT / "starter" / ".agents" / "skills"
TEMPLATE_SKILLS_DIR = (
    REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template" / ".agents" / "skills"
)

EXPECTED_DOCS = (
    "async-and-operations.md",
    "database-and-migrations.md",
    "documentation.md",
    "frontend-and-inertia.md",
    "http-and-routing.md",
    "integrations-and-io.md",
    "models-and-factories.md",
    "structure-and-config.md",
    "testing.md",
    "validation-and-security.md",
)

EXPECTED_SKILLS = (
    "database-and-models",
    "inertia-frontend",
    "queues-and-integrations",
    "testing-karu-apps",
    "validation-and-auth",
    "writing-karu-apps",
)


def test_version_is_0_1_0() -> None:
    assert karu.__version__ == "0.1.0"


def test_bundled_docs_complete_and_linked() -> None:
    root = docs_dir()
    assert root.is_dir()

    docs = list_docs()
    assert docs == EXPECTED_DOCS
    assert len(docs) == 10

    for name in docs:
        content = read_doc(name)
        assert content.strip(), f"Bundled doc {name!r} is empty"

    index = read_doc("documentation.md")
    for name in docs:
        if name == "documentation.md":
            continue
        assert f"({name})" in index, f"documentation.md does not link {name!r}"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "documentation",
        "../README.md",
        "sub/documentation.md",
        "sub\\documentation.md",
        "..documentation.md",
        "documentation.md\x00.txt",
    ],
)
def test_read_doc_rejects_invalid_and_traversal_names(bad_name: str) -> None:
    with pytest.raises(ValueError):
        read_doc(bad_name)


def test_read_doc_missing_file_raises_file_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        read_doc("does-not-exist.md")


def test_starter_and_template_agent_skills_match_identically() -> None:
    starter_skills = tuple(sorted(p.name for p in STARTER_SKILLS_DIR.iterdir() if p.is_dir()))
    template_skills = tuple(sorted(p.name for p in TEMPLATE_SKILLS_DIR.iterdir() if p.is_dir()))
    assert starter_skills == EXPECTED_SKILLS
    assert template_skills == EXPECTED_SKILLS

    for skill in EXPECTED_SKILLS:
        starter_file = STARTER_SKILLS_DIR / skill / "SKILL.md"
        template_file = TEMPLATE_SKILLS_DIR / skill / "SKILL.md"
        assert starter_file.is_file()
        assert template_file.is_file()
        starter_text = starter_file.read_text(encoding="utf-8")
        template_text = template_file.read_text(encoding="utf-8")
        assert starter_text == template_text, f"Skill mismatch for {skill!r}"
        assert starter_text.startswith("---\n")
        assert f"name: {skill}\n" in starter_text
        assert "description:" in starter_text
        assert "karu.docs" in starter_text
