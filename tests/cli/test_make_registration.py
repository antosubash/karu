"""``make:*`` registration: generated classes never leave the app unable to start."""

from __future__ import annotations

import ast
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from karu.queue._make_job import scaffold_job_file
from karu.scaffold import scaffold_app
from karu.scaffold._make_base import database_dir
from karu.scaffold._make_migration import create_migration_file, register_migration
from karu.scaffold._registry import append_entry


def _cli(target: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "main.py", *args],
        cwd=target,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _append(text: str, name: str, *, call: bool = False) -> str | None:
    return append_entry(
        text,
        "ITEMS",
        package="app.items",
        module=f"app.items.{name.lower()}",
        name=name,
        call=call,
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "\n    First(),  # quotes, daily (keep)\n",
            "\n    First(),  # quotes, daily (keep)\n    Second(),\n",
        ),
        (
            "\n    A(),\n    B()  # no, comma\n",
            "\n    A(),\n    B(),  # no, comma\n    Second(),\n",
        ),
        ("\n    # add yours here\n", "\n    # add yours here\n    Second(),\n"),
        ('First("ü", (1, 2)),', '\n    First("ü", (1, 2)),\n    Second(),\n'),
        ("*others,", "\n    *others,\n    Second(),\n"),
    ],
)
def test_existing_entries_and_comments_survive(body: str, expected: str) -> None:
    updated = _append(f"ITEMS = ({body})\n", "Second", call=True)
    assert updated == f"from app.items.second import Second\n\nITEMS = ({expected})\n"
    ast.parse(updated)
    assert _append(updated, "Second", call=True) == updated


def test_import_goes_after_a_multi_line_import_with_a_comment() -> None:
    own = "from app.items.first import (\n    First,\n)  # noqa: F401\n"
    updated = _append(f"{own}\nITEMS = (First,)\n", "Second")
    assert updated is not None
    assert updated.startswith(f"{own}from app.items.second import Second\n\nITEMS")


@pytest.mark.parametrize(
    "text", ["ITEMS = First, Third\n", "ITEMS = [First]\n", "ITEMS = (First())\n", "ITEMS = (\n"]
)
def test_unsupported_registries_are_left_alone(text: str) -> None:
    assert _append(text, "Second") is None


def test_folders_are_chosen_per_kind(tmp_path: Path) -> None:
    (tmp_path / "migrations").mkdir()
    (tmp_path / "database").mkdir()
    assert database_dir(tmp_path, "migrations") == tmp_path / "migrations"
    (tmp_path / "database" / "seeders").mkdir()
    assert database_dir(tmp_path, "seeders") == tmp_path / "database" / "seeders"
    (tmp_path / "database" / "migrations").mkdir()
    assert database_dir(tmp_path, "migrations") == tmp_path / "database" / "migrations"
    assert database_dir(tmp_path, "factories") == tmp_path / "database" / "factories"


def test_migration_alias_avoids_names_the_registry_already_uses(tmp_path: Path) -> None:
    directory = tmp_path / "app" / "database" / "migrations"
    directory.mkdir(parents=True)
    init = directory / "__init__.py"
    init.write_text("CREATE_POSTS = object()\nMIGRATIONS = (CREATE_POSTS,)\n", encoding="utf-8")
    _, full = create_migration_file(directory, "create_posts", now=datetime(2026, 1, 1))
    assert register_migration(directory, full, "create_posts", root=tmp_path)
    text = init.read_text(encoding="utf-8")
    assert "MIGRATION as CREATE_POSTS_20260101000000" in text
    assert "    CREATE_POSTS,\n    CREATE_POSTS_20260101000000,\n" in text


def test_keyword_module_names_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="keyword"):
        scaffold_job_file("Import", tmp_path)
    assert not list(tmp_path.iterdir())


def test_clashing_names_are_refused_and_the_app_still_starts(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for args, clash in (
        (("make:command", "SendMail"), ("make:command", "SendMailCommand")),
        (("make:seeder", "Post"), ("make:seeder", "PostSeeder")),
    ):
        first = _cli(target, *args)
        assert first.returncode == 0, first.stdout + first.stderr
        refused = _cli(target, *clash)
        assert refused.returncode == 1
        assert "already registered" in refused.stdout + refused.stderr
        again = _cli(target, *args, "--force")
        assert again.returncode == 0, again.stdout + again.stderr
    keyword = _cli(target, "make:command", "Import")
    assert keyword.returncode == 1
    assert "keyword" in keyword.stdout + keyword.stderr
    assert not (target / "app" / "commands" / "import.py").exists()
    listed = _cli(target, "list")
    assert listed.returncode == 0, listed.stdout + listed.stderr
    assert "app:send-mail" in listed.stdout
