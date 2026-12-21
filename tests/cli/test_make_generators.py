"""Round-5 DX regressions for F7: `make:*` generators produce idiomatic, checkable code."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from karu.scaffold import scaffold_app
from karu.scaffold._make_migration import create_migration_file, register_migration


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_", "PYTEST_"))}
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300, check=False
    )


def _cli(target: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run([sys.executable, "main.py", *args], target)


def test_same_second_migrations_get_increasing_unique_stamps(tmp_path: Path) -> None:
    now = datetime(2026, 12, 20, 21, 56, 30)
    first, _ = create_migration_file(tmp_path, "create_quiz_questions", now=now)
    second, _ = create_migration_file(tmp_path, "create_quiz_attempts", now=now)
    assert first.name < second.name
    assert first.name[:15] != second.name[:15]
    with pytest.raises(FileExistsError):
        create_migration_file(tmp_path, "create_quiz_attempts", now=now)


def test_create_and_alter_migrations_are_inferred(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1)
    created, _ = create_migration_file(tmp_path, "create_posts_table", now=now)
    assert 'schema.create("posts"' in created.read_text(encoding="utf-8")
    altered, _ = create_migration_file(tmp_path, "add_slug_to_posts", now=now)
    text = altered.read_text(encoding="utf-8")
    assert 'schema.alter("posts"' in text
    assert 't.string("slug"' in text


def test_register_migration_appends_import_and_tuple_entry(tmp_path: Path) -> None:
    root = tmp_path
    migrations = root / "app" / "migrations"
    now = datetime(2026, 1, 1)
    _, full = create_migration_file(migrations, "create_posts", now=now)
    assert register_migration(migrations, full, "create_posts", root=root)
    _, full2 = create_migration_file(migrations, "create_tags", now=now)
    assert register_migration(migrations, full2, "create_tags", root=root)
    init = (migrations / "__init__.py").read_text(encoding="utf-8")
    assert f"from app.migrations.{full} import MIGRATION as CREATE_POSTS" in init
    assert "CREATE_POSTS,\n    CREATE_TAGS," in init


def test_generators_produce_code_that_tests_lints_and_type_checks(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    steps = [
        ("make:model", "BlogPost", "-m", "-f"),
        ("make:migration", "add_slug_to_blog_posts"),
        ("make:handler", "BlogPosts"),
        ("make:test", "BlogPosts"),
        ("make:listener", "SendWelcomeEmail", "--event=UserRegistered"),
        ("make:command", "PruneDrafts"),
        ("make:seeder", "BlogPostSeeder"),
    ]
    outputs = []
    for step in steps:
        res = _cli(target, *step)
        assert res.returncode == 0, res.stdout + res.stderr
        outputs.append(res.stdout)
    joined = "\n".join(outputs)
    # Short, copyable, app-relative paths (never wrapped mid-name).
    assert "Created app/models/blog_post.py" in joined
    assert "Created tests/test_blog_posts.py" in joined
    assert "Options(commands=(PruneDrafts(),))" in joined
    for rel in (
        "app/models/blog_post.py",
        "app/factories/blog_post_factory.py",
        "app/handlers/blog_posts.py",
        "app/listeners/send_welcome_email.py",
        "app/commands/prune_drafts.py",
        "app/seeders/blog_post_seeder.py",
        "app/factories/__init__.py",
    ):
        assert (target / rel).is_file(), rel
    assert not (target / "tests" / "__init__.py").exists()
    registry = (target / "app" / "migrations" / "__init__.py").read_text(encoding="utf-8")
    assert "CREATE_BLOG_POSTS" in registry
    assert "ADD_SLUG_TO_BLOG_POSTS" in registry

    # The registered migrations actually run, in order.
    migrate = _cli(target, "migrate")
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert migrate.stdout.index("create_blog_posts") < migrate.stdout.index("add_slug")

    tests = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly"], target)
    assert tests.returncode == 0, tests.stdout[-3000:]
    lint = _run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], target)
    assert lint.returncode == 0, lint.stdout[-3000:]
    fmt = _run([sys.executable, "-m", "ruff", "format", "--check", "--no-cache", "."], target)
    assert fmt.returncode == 0, fmt.stdout[-3000:]
    ty = shutil.which("ty", path=str(Path(sys.executable).parent))
    if ty is not None:
        checked = _run([ty, "check", "--python", sys.executable, "."], target)
        assert checked.returncode == 0, checked.stdout[-3000:]


def test_generator_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    assert _cli(target, "make:handler", "Posts").returncode == 0
    again = _cli(target, "make:handler", "Posts")
    assert again.returncode == 1
    assert "--force" in again.stdout
    assert _cli(target, "make:handler", "Posts", "--force").returncode == 0
    dup = _cli(target, "make:migration", "create_things")
    assert dup.returncode == 0
    assert _cli(target, "make:migration", "create_things").returncode == 1
