"""Where a scaffolded app installs ``karu`` from (``karu new --karu-source``).

Karu is not published on PyPI yet, so a generated ``pyproject.toml`` that only says
``karu[sqlite]`` cannot be installed. ``karu new`` therefore writes a
``[tool.uv.sources]`` entry pointing at the karu it runs from (a source checkout), a git
URL, or nothing (``pypi``).
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

__all__ = ["KARU_SOURCE_HELP", "detect_karu_project", "resolve_karu_source", "source_toml"]

KARU_SOURCE_HELP = (
    "auto (default: this karu's source checkout, else PyPI), pypi, a path to a karu "
    "checkout, or git+<url>[@<rev>]"
)

type KaruSource = dict[str, str | bool]


def _is_karu_project(path: Path) -> bool:
    pyproject = path / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    return data.get("project", {}).get("name") == "karu"


def detect_karu_project() -> Path | None:
    """The ``packages/karu`` project directory when karu is imported from a source checkout."""
    import karu

    candidate = Path(karu.__file__).resolve().parent.parent.parent  # <project>/src/karu
    return candidate if _is_karu_project(candidate) else None


def _project_at(path: Path) -> Path:
    for candidate in (path, path / "packages" / "karu"):
        if _is_karu_project(candidate):
            return candidate.resolve()
    raise ValueError(
        f"--karu-source path {str(path)!r} is not a karu checkout "
        "(expected pyproject.toml for 'karu' there or in packages/karu)."
    )


def resolve_karu_source(spec: str | None) -> KaruSource | None:
    """Turn a ``--karu-source`` value into a uv source table (``None``: install from PyPI)."""
    value = (spec or "auto").strip()
    if value == "pypi":
        return None
    if value == "auto":
        detected = detect_karu_project()
        return {"path": str(detected), "editable": True} if detected is not None else None
    if value.startswith("git+"):
        url, _, rev = value.removeprefix("git+").partition("@")
        if "://" not in url:
            raise ValueError(f"Invalid --karu-source git URL: {value!r}.")
        source: KaruSource = {"git": url}
        if rev:
            source["rev"] = rev
        source["subdirectory"] = "packages/karu"
        return source
    return {"path": str(_project_at(Path(value).expanduser())), "editable": True}


def _relative_if_shared_tree(path: Path, target: Path) -> str:
    """Relative path when the app lives inside the karu checkout (portable), else absolute."""
    repo_root = path.parent.parent
    if target.resolve().is_relative_to(repo_root):
        return Path(os.path.relpath(path, target.resolve())).as_posix()
    return path.as_posix()


def source_toml(source: KaruSource | None, target: Path) -> str:
    """Render the ``[tool.uv.sources]`` table for ``source`` (empty for PyPI)."""
    if source is None:
        return ""
    fields: list[str] = []
    for key, value in source.items():
        if key == "path":
            value = _relative_if_shared_tree(Path(str(value)), target)
        rendered = "true" if value is True else "false" if value is False else json.dumps(value)
        fields.append(f"{key} = {rendered}")
    return "[tool.uv.sources]\nkaru = { " + ", ".join(fields) + " }\n\n"
