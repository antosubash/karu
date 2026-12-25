"""Lazy exports stay typed: a misspelled import from one of these packages is an error."""

from __future__ import annotations

import ast
import importlib
import shutil
import subprocess
from pathlib import Path

import pytest

import karu

_SOURCE = Path(karu.__file__).parent
_LAZY = sorted(
    ".".join(("karu", *path.parent.relative_to(_SOURCE).parts))
    for path in _SOURCE.rglob("__init__.py")
    if "_starter_template" not in path.parts
    and "def __getattr__(" in path.read_text(encoding="utf-8")
)


@pytest.mark.parametrize("module", _LAZY)
def test_getattr_is_hidden_from_type_checkers(module: str) -> None:
    source = Path(str(importlib.import_module(module).__file__)).read_text(encoding="utf-8")
    top_level = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
    assert "__getattr__" not in [node.name for node in top_level]


def test_a_misspelled_lazy_import_fails_the_type_check(tmp_path: Path) -> None:
    ty = shutil.which("ty")
    assert ty is not None
    (tmp_path / "typo.py").write_text(
        "".join(f"from {module} import NoSuchName\n" for module in _LAZY)
    )
    found = subprocess.run(  # noqa: S603
        [ty, "check", "--output-format", "concise", "typo.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"VIRTUAL_ENV": str(Path(ty).parent.parent), "HOME": str(tmp_path)},
    )
    assert found.stdout.count("missing-module-member") == len(_LAZY), found.stdout
