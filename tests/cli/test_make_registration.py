"""``make:*`` registration: generated classes never leave the app unable to start."""

from __future__ import annotations

import ast
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from karu.scaffold import scaffold_app
from karu.scaffold._make_base import database_dir
from karu.scaffold._make_migration import create_migration_file, register_migration
from karu.scaffold._registry import append_entry, append_listener, export_class

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)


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


def test_names_bound_to_something_else_are_left_alone() -> None:
    other = "from vendor.second import Second\n\nITEMS = (Second(),)\n"
    assert _append(other, "Second", call=True) is None
    assert _append("class Second: ...\n\n\nITEMS = ()\n", "Second") is None
    guarded = "if TYPE_CHECKING:\n    from .second import Second\n\nITEMS = ()\n"
    assert _append(guarded, "Second") is None
    imported = "from .second import Second\n\nITEMS = ()\n"
    assert _append(imported, "Second") == "from .second import Second\n\nITEMS = (Second,)\n"


def test_unusual_line_separators_do_not_shift_the_edit() -> None:
    updated = _append('\x0c\nITEMS = (\n    A("é\u2028é"),  # x\n)\n', "Second")
    assert updated is not None
    assert '    A("é\u2028é"),  # x\n    Second,\n)' in updated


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


def test_clashing_names_are_refused_and_the_app_still_starts(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for args, clash, rel in (
        (
            ("make:command", "SendMail"),
            ("make:command", "SendMailCommand"),
            "commands/send_mail.py",
        ),
        (("make:seeder", "Post"), ("make:seeder", "PostSeeder"), "database/seeders/post.py"),
    ):
        first = _cli(target, *args)
        assert first.returncode == 0, first.stdout + first.stderr
        refused = _cli(target, *clash)
        assert refused.returncode == 1
        assert "already registered" in refused.stdout + refused.stderr
        elsewhere = _cli(target, *clash, "--dir=lib")
        assert elsewhere.returncode == 0, elsewhere.stdout + elsewhere.stderr
        single = target / "app" / rel
        single.write_text(single.read_text("utf-8").replace('"', "'"), encoding="utf-8")
        again = _cli(target, *args, "--force")
        assert again.returncode == 0, again.stdout + again.stderr
    keyword = _cli(target, "make:command", "Import")
    assert keyword.returncode == 1
    assert "keyword" in keyword.stdout + keyword.stderr
    assert not (target / "app" / "commands" / "import.py").exists()
    assert _cli(target, "make:test", "Import").returncode == 0
    listed = _cli(target, "list")
    assert listed.returncode == 0, listed.stdout + listed.stderr
    assert "app:send-mail" in listed.stdout


def _export(text: str, name: str = "Post") -> str | None:
    return export_class(text, package="app.models", module=f"app.models.{name.lower()}", name=name)


def test_models_are_exported_in_the_order_that_ruff_wants() -> None:
    imports = "from app.models.base import Base\nfrom app.models.user import User\n"
    text = f'{imports}\n__all__ = ["Base", "User"]\n'
    updated = _export(text)
    assert updated == (
        "from app.models.base import Base\nfrom app.models.post import Post\n"
        'from app.models.user import User\n\n__all__ = ["Base", "Post", "User"]\n'
    )
    assert _export(updated) == updated
    long = _export(text.replace('"User"', '"User", "' + "A" * 80 + '"'))
    assert long is not None
    assert '__all__ = [\n    "AAAA' in long
    assert long.endswith('    "Post",\n    "User",\n]\n')


@pytest.mark.parametrize(
    "text",
    [
        "from app.models.base import Base\n",
        '__all__ = ["Base"] + OTHERS\n',
        '__all__ = [\n    "Base",  # first\n]\n',
        "__all__ = [name]\n",
        'from vendor import Post\n\n__all__ = ["Post"]\n',
        "__all__ = [\n",
    ],
)
def test_unusual_model_exports_are_left_alone(text: str) -> None:
    assert _export(text) is None


def test_a_model_is_exported_above_the_list_whatever_the_file_looks_like() -> None:
    assert _export("__all__ = []") == ('from app.models.post import Post\n\n__all__ = ["Post"]')
    relative = _export('from .user import User\n\n__all__ = ["User"]\n')
    assert relative is not None
    assert relative.index("import Post") < relative.index("__all__")
    late = _export("__all__ = []\n\nfrom app.models.user import User\n")
    assert late is not None
    assert late.startswith("from app.models.post import Post\n")


def test_listeners_are_listed_with_their_event() -> None:
    def add(text: str) -> str | None:
        return append_listener(
            text,
            package="app.listeners",
            module="app.listeners.greet",
            name="greet",
            event_module="app.events.joined",
            event="Joined",
        )

    updated = add("from typing import Any\n\nLISTENERS: tuple[Any, ...] = ()\n")
    assert updated == (
        "from typing import Any\n\nfrom app.events.joined import Joined\n"
        "from app.listeners.greet import greet\n\n"
        "LISTENERS: tuple[Any, ...] = ((Joined, greet),)\n"
    )
    assert add(updated) == updated
    assert add("from vendor import Joined\n\nLISTENERS = ()\n") is None
    assert add("LISTENERS = build()\n") is None
    other = "from app.listeners.greet import greet\n\nLISTENERS = ((Left, greet),)\n"
    assert add(other) is None
