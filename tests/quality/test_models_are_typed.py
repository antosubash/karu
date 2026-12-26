"""An app's models type check with mypy too, which the repository itself doesn't use."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_MODELS = """\
from karu import orm
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(orm.Model, DeclarativeBase):
    pass


class Post(orm.Timestamps, orm.SoftDeletes, orm.UlidKey, Base):
    __tablename__ = "posts"

    title: Mapped[str] = mapped_column()


Post(title="a")
Post("a")  # type: ignore[call-arg]
"""


def test_mypy_accepts_an_apps_models(tmp_path: Path) -> None:
    (tmp_path / "models.py").write_text(_MODELS)
    # --warn-unused-ignores fails the run if a positional argument is ever accepted.
    checked = subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", "--warn-unused-ignores", "models.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
