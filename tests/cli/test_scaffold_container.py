"""``karu new`` writes a Dockerfile, and keeps secrets and local files out of the image."""

from __future__ import annotations

from pathlib import Path

import pytest

from karu.scaffold.generator import scaffold_app


@pytest.mark.parametrize("kind", ["react", "ssr", "api"])
def test_a_new_app_has_container_files(kind: str, tmp_path: Path) -> None:
    app = scaffold_app(
        "shop", dest_dir=tmp_path, karu_source="pypi", api=kind == "api", ssr=kind == "ssr"
    )

    ignored = (app / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for path in ("**/.env", "**/.env.*", "**/*.env", "**/.venv", "**/node_modules", "storage"):
        assert path in ignored
    dockerfile = (app / "Dockerfile").read_text(encoding="utf-8")
    assert "{{" not in dockerfile and "%" not in dockerfile
    assert "docker build -t shop ." in dockerfile
    assert "USER app" in dockerfile
    assert "apt-get install -y --no-install-recommends git" in dockerfile  # for git sources
    # Only the React app has assets to build.
    assert ("pnpm run build" in dockerfile) == (kind == "react")
