"""Where a scaffolded app installs ``karu`` from (``karu new --karu-source``).

When run from an installed package (such as PyPI), ``karu new`` leaves ``karu`` to install
from PyPI. When run from a source checkout, it writes a ``[tool.uv.sources]`` entry pointing
at that checkout (override with ``--karu-source=pypi``, a path, or a git URL).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

__all__ = [
    "KARU_SOURCE_HELP",
    "KaruSource",
    "detect_karu_project",
    "resolve_karu_source",
    "source_toml",
]

KARU_SOURCE_HELP = (
    "auto (default: this karu's source checkout, else PyPI), pypi, a path to a karu "
    "checkout, or git+<url>[@<rev>]"
)

# The user in ``ssh://git@host/path`` is part of the URL; an ``@`` after the host starts the rev.
_GIT_URL_RE = re.compile(r"(\w+://[^/]*/[^@]+)(?:@(.*))?")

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
        match = _GIT_URL_RE.fullmatch(value.removeprefix("git+"))
        if match is None:
            raise ValueError(f"Invalid --karu-source git URL: {value!r}.")
        url, rev = match.groups()
        source: KaruSource = {"git": url}
        if rev:
            source["rev"] = rev
        source["subdirectory"] = "packages/karu"
        return source
    return {"path": str(_project_at(Path(value).expanduser())), "editable": True}


def _repo_root(karu_path: Path) -> Path:
    """The karu checkout root: ``<repo>`` for ``<repo>/packages/karu``, else ``karu_path``."""
    resolved = karu_path.resolve()
    return resolved.parent.parent if resolved.parent.name == "packages" else resolved


def _relative_if_shared_tree(path: Path, target: Path, repo_root: Path | None) -> str:
    """Relative path when the app lives inside the karu checkout (portable), else absolute."""
    resolved = path.resolve()
    if repo_root is not None and target.resolve().is_relative_to(repo_root):
        return Path(os.path.relpath(resolved, target.resolve())).as_posix()
    return resolved.as_posix()


_CONTRIB_GIT_URL = "https://github.com/antosubash/karu-contrib.git"


def _beside(source: KaruSource, package: str) -> KaruSource:
    """Where ``package`` is in the same checkout or companion repo as karu."""
    if package == "karu-contrib":
        if "path" in source:
            sibling = _repo_root(Path(str(source["path"]))).parent / "karu-contrib"
            if (sibling / "pyproject.toml").is_file():
                return {"path": str(sibling), "editable": True}
        return {"git": _CONTRIB_GIT_URL}
    if "git" in source:
        return source | {"subdirectory": f"packages/{package}"}
    path = Path(str(source["path"])).parent / package
    if not (path / "pyproject.toml").is_file():
        raise ValueError(f"The karu checkout has no {package} beside it, at {path}.")
    return source | {"path": str(path)}


def source_toml(source: KaruSource | None, target: Path, *, packages: tuple[str, ...] = ()) -> str:
    """Render the ``[tool.uv.sources]`` table for ``source`` (empty for PyPI).

    ``packages`` names the packages of karu's repository that the app uses too.
    """
    if source is None:
        return ""
    repo_root = _repo_root(Path(str(source["path"]))) if "path" in source else None
    sources = {"karu": source} | {name: _beside(source, name) for name in packages}
    lines = [_source_line(name, table, target, repo_root) for name, table in sources.items()]
    return "[tool.uv.sources]\n" + "".join(lines) + "\n"


def _source_line(name: str, source: KaruSource, target: Path, repo_root: Path | None) -> str:
    fields: list[str] = []
    for key, value in source.items():
        if key == "path":
            value = _relative_if_shared_tree(Path(str(value)), target, repo_root)
        rendered = "true" if value is True else "false" if value is False else json.dumps(value)
        fields.append(f"{key} = {rendered}")
    return f"{name} = {{ " + ", ".join(fields) + " }\n"
