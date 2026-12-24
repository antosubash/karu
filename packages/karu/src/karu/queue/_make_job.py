"""Scaffolding helper for the `make:job` console command."""

from __future__ import annotations

import keyword
import re
from pathlib import Path

from karu.strings.case import snake

__all__ = ["JOB_NAME_RE", "camel_to_snake", "render_job_source", "scaffold_job_file"]

JOB_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def camel_to_snake(name: str) -> str:
    """Convert a CamelCase job class name to a snake_case module stem."""
    return snake(name)


def render_job_source(class_name: str, *, queue: str = "default") -> str:
    """Render a Ruff-clean JSON-serializable queue job module."""
    return (
        f'"""Queue job: {class_name}."""\n\n'
        "from __future__ import annotations\n\n"
        "from dataclasses import dataclass\n\n"
        "from karu.queue import job\n\n\n"
        f'@job(queue="{queue}")\n'
        "@dataclass(slots=True)\n"
        f"class {class_name}:\n"
        "    async def handle(self) -> None:\n"
        '        """Execute the job."""\n'
    )


def scaffold_job_file(class_name: str, target_dir: Path, *, queue: str = "default") -> Path:
    """Validate class_name and write the generated job file under target_dir."""
    if (
        not JOB_NAME_RE.fullmatch(class_name)
        or keyword.iskeyword(class_name)
        or keyword.iskeyword(camel_to_snake(class_name))
    ):
        raise ValueError(
            f"Invalid job name {class_name!r}. Must not be a Python keyword (in any case) and "
            "must match ^[A-Za-z][A-Za-z0-9_]{0,63}$."
        )
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{camel_to_snake(class_name)}.py"
    if path.exists():
        raise FileExistsError(f"Job file already exists: {path}")
    path.write_text(render_job_source(class_name, queue=queue), encoding="utf-8")
    return path
