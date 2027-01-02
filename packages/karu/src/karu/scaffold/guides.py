"""``karu agents:update``: bring an app's agent guides up to the installed Karu."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu.console.command import ConsoleContext
from karu.scaffold._agents_record import is_unchanged, record_agents
from karu.scaffold._common import SKIP_NAMES, app_kind, walk_files
from karu.scaffold.generator import GUIDE_PATHS, REACT_SKILL, app_replacements, read_template

__all__ = ["AgentsUpdateCommand", "update_guides"]

_AGENTS = "AGENTS.md"
_NEW = f"{_AGENTS}.new"


def _app_name(root: Path) -> str:
    """The name ``karu new`` was given, or an error outside a Karu app."""
    try:
        with (root / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle).get("project", {})
    except FileNotFoundError:
        project = {}
    dependencies = project.get("dependencies", [])
    uses_karu = any(re.match(r"karu(?![\w.-])", dep, re.IGNORECASE) for dep in dependencies)
    if not (uses_karu and (root / "app" / "bootstrap.py").is_file()):
        raise ValueError("Run this in the directory of a Karu app, next to its pyproject.toml.")
    try:
        first_line = (root / _AGENTS).read_text(encoding="utf-8").partition("\n")[0]
    except FileNotFoundError:
        first_line = ""
    return first_line.removeprefix("# ").strip() if first_line.startswith("# ") else root.name


def _shipped(root: Path) -> Iterator[tuple[str, bytes]]:
    """Every guide file this Karu gives an app like the one in ``root``."""
    name, kind = _app_name(root), app_kind(root)
    replacements = app_replacements(name, kind)
    template = files("karu").joinpath("_starter_template")
    skip = SKIP_NAMES if kind == "react" else SKIP_NAMES | {REACT_SKILL}
    for guide in GUIDE_PATHS:
        source = template.joinpath(guide)
        found = walk_files(source, f"{guide}/", skip=skip) if source.is_dir() else [(source, guide)]
        for file, rel in found:
            content = read_template(file, replacements)
            if isinstance(content, str):  # a Windows checkout of Karu has CRLF templates
                content = content.replace("\r\n", "\n").encode()
            yield rel, content


def _holds(path: Path, content: bytes) -> bool:
    """Whether ``path`` has this content, whatever its line endings are."""
    return path.is_file() and path.read_bytes().replace(b"\r\n", b"\n") == content


def update_guides(root: Path, *, force: bool = False) -> list[tuple[str, str]]:
    """Write the guides that are missing or old and return ``(what, path)`` for each.

    The skills Karu ships are replaced. ``AGENTS.md`` is where an app keeps its own rules, so
    one that was changed is left alone and the new text goes to ``AGENTS.md.new``, unless
    ``force``.
    ``CLAUDE.md`` is only written when it is missing.
    """
    changes: list[tuple[str, str]] = []
    for rel, content in _shipped(root):
        target = root / rel
        exists = target.exists()
        what = "Updated" if exists else "Added"
        if rel == _AGENTS:
            if exists and not force and not _holds(target, content) and not is_unchanged(root):
                rel, target, what = _NEW, root / _NEW, "Wrote"
            else:
                # Nothing is left to merge into AGENTS.md.
                (root / _NEW).unlink(missing_ok=True)
                record_agents(root, content)
        if _holds(target, content) or (rel == "CLAUDE.md" and exists):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        changes.append((what, rel))
    return changes


class AgentsUpdateCommand:
    """Refresh ``AGENTS.md`` and the agent skills after upgrading Karu."""

    name = "agents:update"
    with_startup_hooks = False
    description = "Update the app's AGENTS.md and agent skills to the installed Karu."
    params = ()

    async def handle(self, c: ConsoleContext) -> int:
        root = c.base_path if c.base_path is not None else resolve_app_root(c.app)
        try:
            changes = update_guides(root, force=c.force)
        except ValueError as exc:
            c.error(str(exc))
            return 1
        for what, rel in changes:
            c.echo(f"{what} {rel}")
        if (root / _NEW).is_file():
            c.warning(
                f"Your {_AGENTS} was kept. Merge {_NEW} into it and delete the new file, "
                "or run again with --force to replace it."
            )
        elif not changes:
            c.info("The guides are up to date.")
        return 0
