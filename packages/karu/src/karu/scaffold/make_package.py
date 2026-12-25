"""``make:package``: a new reusable package, in the shape of the ``building-packages`` skill."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import karu
from karu._internal.fs import resolve_app_root
from karu.console.command import ConsoleContext
from karu.scaffold._make_base import make_params, snake_case
from karu.scaffold.source import KaruSource, resolve_karu_source, source_toml

__all__ = ["MakePackageCommand"]

_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")

_PYPROJECT = """[project]
name = "karu-{slug}"
version = "0.1.0"
description = "{title} for Karu apps"
readme = "README.md"
requires-python = ">=3.12"
dependencies = ["karu[db]>={version}"]

[dependency-groups]
dev = ["karu[sqlite,testing]", "pytest>=8", "pytest-asyncio>=0.24", "ruff>=0.8", "ty>=0.0.29"]

{sources}[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/karu_{snake}"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
testpaths = ["tests"]
pythonpath = ["src"]

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.ruff.lint]
select = ["E", "W", "F", "I", "B", "UP", "S", "SIM", "RUF", "ANN", "ASYNC", "N"]

[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = ["S101"]
"""

_README = """# karu-{slug}

{title} for Karu apps.

## Add it to an app

```bash
uv add karu-{slug}
```

```python
from karu_{snake} import {name}Package

Options(packages=({name}Package(),))
```

## What it brings

Settings, options, commands and routes: none yet.
"""

_CHANGELOG = """# Changelog

## 0.1.0

- First version.
"""

_GITIGNORE = """.venv/
__pycache__/
*.py[cod]
.pytest_cache/
.ruff_cache/
/dist/
"""

_INIT = '''"""{title} for Karu apps."""

from karu_{snake}.package import {name}Package

__all__ = ["{name}Package"]
'''

_PACKAGE = '''"""What the package adds to an app."""

from __future__ import annotations

from dataclasses import dataclass

from karu import Registrar


@dataclass(frozen=True, slots=True)
class {name}Package:
    """Add an instance to ``Options(packages=...)``. Its options are its fields."""

    def register(self, r: Registrar) -> None:
        """Register routes, commands, migrations and the rest, such as ``r.commands(...)``."""
        del r
'''

_TEST = '''"""The package's shape, and what it does in a small app."""

from __future__ import annotations

from karu.testing.contracts import contract_package

from karu_{snake} import {name}Package


async def test_the_package_follows_the_standard() -> None:
    await contract_package({name}Package())
'''


def _karu_source(app_root: Path) -> KaruSource | None:
    """Where the app installs karu from, so that both get the same one."""
    project = app_root / "pyproject.toml"
    data = tomllib.loads(project.read_text(encoding="utf-8")) if project.is_file() else {}
    source = data.get("tool", {}).get("uv", {}).get("sources", {}).get("karu")
    if isinstance(source, dict) and "git" in source:
        return source
    if isinstance(source, dict) and "path" in source:
        return {**source, "path": str((app_root / source["path"]).resolve())}
    return resolve_karu_source("auto")


class MakePackageCommand:
    """Write a folder ``karu-<name>`` with a package that works and registers nothing yet."""

    name = "make:package"
    with_startup_hooks = False
    description = "Create a reusable package karu-<name>, beside the app or in --dir."
    params = make_params()

    async def handle(self, c: ConsoleContext) -> int:
        raw: str = c.params["name"]
        snake = snake_case(raw.replace("-", "_")).removeprefix("karu_").removesuffix("_package")
        if _NAME_RE.fullmatch(snake) is None:
            c.error(f"Invalid name {raw!r}: use letters, digits and dashes (e.g. announcements).")
            return 1
        slug = snake.replace("_", "-")
        root = resolve_app_root(c.app).resolve()
        parent = c.params["directory"] or root.parent
        target = parent / f"karu-{slug}"
        if target.exists():
            c.error(f"{target} already exists.")
            return 1
        words = {
            "slug": slug,
            "snake": snake,
            "name": snake.title().replace("_", ""),
            "title": snake.replace("_", " ").capitalize(),
            "version": karu.__version__,
            "sources": source_toml(_karu_source(root), target),
        }
        for path, content in {
            "pyproject.toml": _PYPROJECT,
            "README.md": _README,
            "CHANGELOG.md": _CHANGELOG,
            ".gitignore": _GITIGNORE,
            f"src/karu_{snake}/__init__.py": _INIT,
            f"src/karu_{snake}/package.py": _PACKAGE,
            f"src/karu_{snake}/py.typed": "",
            "tests/test_package.py": _TEST,
        }.items():
            file = target / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content.format(**words), encoding="utf-8")
        c.info(f"Created {target}")
        c.info(f"Add it to this app: uv add --editable {target}")
        return 0
