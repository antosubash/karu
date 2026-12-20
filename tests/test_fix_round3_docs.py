"""NEW-2/NEW-3: documented commands must exist for the binary they name; no false guarantees."""

from __future__ import annotations

import re
from pathlib import Path

import karu
from karu.console.builtin import standalone_commands

_DOC_DIRS = (
    Path(karu.__file__).parent / "docs",
    Path(karu.__file__).parent / "_starter_template",
)
_REPO = Path(__file__).resolve().parents[1]
_FILES = [
    f
    for d in _DOC_DIRS
    for f in d.rglob("*")
    if f.suffix in {".md", ".jinja", ".tmpl"} and f.is_file()
] + [p for p in (_REPO / "README.md", _REPO / "starter" / "README.md") if p.exists()]
_STANDALONE = {c.name for c in standalone_commands()}
_BIN_RE = re.compile(r"(?:\.venv/bin/|uv run (?:--no-sync )?|^\s*)karu\s+([a-z][\w:-]*)", re.M)


def _starter_commands() -> set[str]:
    import os
    import subprocess
    import sys

    env = {**os.environ, "APP_KEY": "base64:" + "A" * 43 + "="}
    res = subprocess.run(
        [sys.executable, "main.py", "list"],
        cwd=_REPO / "starter",
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return set(re.findall(r"^\W*([a-z][\w:-]*)\s", res.stdout, re.M))  # "│ queue:work │"


def test_documented_karu_binary_commands_exist() -> None:
    """`karu <cmd>` must be a standalone command or an app command the binary delegates to."""
    known = _STANDALONE | _starter_commands()
    bad: list[str] = []
    for f in _FILES:
        text = f.read_text(encoding="utf-8")
        for m in _BIN_RE.finditer(text):
            if m.group(1) not in known:
                bad.append(f"{f.name}:{text[: m.start()].count(chr(10)) + 1}: karu {m.group(1)}")
    assert not bad, f"documented `karu` commands that do not exist: {bad}"


def test_docs_do_not_promise_exactly_once_callbacks() -> None:
    text = "\n".join(f.read_text(encoding="utf-8") for f in _FILES)
    assert not re.search(r"callbacks? (?:fire|run)s? exactly once", text, re.I)
    assert not re.search(r"fires exactly once across all workers", text, re.I)
    assert "at-most-once" in text


def test_supervisor_form_in_docs_works_for_the_starter_entrypoint() -> None:
    """`python main.py queue:work` exists; the standalone CLI (no app) does not have it."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "APP_KEY": "base64:" + "A" * 43 + "="}
    starter = _REPO / "starter"
    app = subprocess.run(
        [sys.executable, "main.py", "list"], cwd=starter, env=env, capture_output=True, text=True
    )
    assert app.returncode == 0, app.stderr
    for cmd in ("queue:work", "schedule:work", "serve"):
        assert cmd in app.stdout
    standalone = subprocess.run(
        [sys.executable, "-m", "karu.cli", "list"], capture_output=True, text=True
    )
    assert "queue:work" not in standalone.stdout
    docs = (Path(karu.__file__).parent / "docs" / "async-and-operations.md").read_text()
    assert "exec .venv/bin/python main.py queue:work" in docs
