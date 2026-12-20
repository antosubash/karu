"""Shared template snippets for pure-Python Karu scaffolds."""

from __future__ import annotations

__all__ = ["python_pyproject_toml"]


def python_pyproject_toml(description: str) -> str:
    """Render the shared pyproject.toml for pure-Python app scaffolds."""
    return (
        "[project]\n"
        'name = "{{app_slug}}"\n'
        'version = "0.1.0"\n'
        f'description = "{description}"\n'
        'requires-python = ">=3.12"\n'
        'dependencies = ["karu[sqlite]"]\n'
        "\n"
        "[dependency-groups]\n"
        'dev = ["pytest>=8", "pytest-asyncio>=0.24", "ruff>=0.8"]\n'
        "\n"
        "[tool.uv]\n"
        "package = false\n"
        "\n"
        "[tool.pytest.ini_options]\n"
        'asyncio_mode = "auto"\n'
        'asyncio_default_fixture_loop_scope = "function"\n'
        'testpaths = ["tests"]\n'
        'pythonpath = ["."]\n'
        "\n"
        "[tool.ruff]\n"
        "line-length = 100\n"
        'target-version = "py312"\n'
        "\n"
        "[tool.ruff.lint.isort]\n"
        'known-first-party = ["app"]\n'
    )
