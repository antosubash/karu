"""The "Build Login" guide: followed in a new app, it passes the app's own checks."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from scaffolded_apps import assert_checks_pass, cli

import karu
from karu.scaffold import scaffold_app

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = [pytest.mark.docs, pytest.mark.timeout(600)]

GUIDE = Path(karu.__file__).parent / "docs" / "authentication.md"
FILE = re.compile(r"^`([^`\n]+)`\n\n```(?:python|tsx)\n(.*?)^```$", re.MULTILINE | re.DOTALL)


def _snippet(text: str, intro: str) -> str:
    return text.split(intro, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{path.name} no longer has {old!r}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_guide_works_in_a_new_app(tmp_path: Path) -> None:
    text = GUIDE.read_text(encoding="utf-8")
    target = scaffold_app("demo", dest_dir=tmp_path)
    commands = re.findall(r"^uv run python main\.py (make:.*)$", text, re.MULTILINE)
    assert len(commands) == 11
    for command in commands:
        done = cli(target, *shlex.split(command))
        assert done.returncode == 0, done.stdout + done.stderr

    files = FILE.findall(text)
    assert len(files) == 20
    for name, code in files:
        if "<time>" in name:
            (path,) = target.glob(name.replace("<time>", "*"))
            code = code.replace(name.rpartition("/")[2].removesuffix(".py"), path.stem)
        else:
            path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")

    user = target / "app/models/user.py"
    _replace(user, "from karu import orm\n", "from karu import orm\nfrom karu.dates import now\n")
    example = _snippet(text, "the three methods of `MustVerifyEmail`")
    methods = "    def " + example.split("    def ", 1)[1]
    _replace(user, "    def auth_id(self)", f"{methods}\n    def auth_id(self)")

    web = target / "app/routes/web.py"
    before = web.read_text(encoding="utf-8").split("def _web_routes", 1)[0]
    web.write_text(before + _snippet(text, "replace `_web_routes`"), encoding="utf-8")
    _replace(
        web,
        "from karu.config import Config\n",
        "from karu.auth import Authenticate, RedirectIfAuthenticated, RequireVerifiedEmail\n"
        "from karu.config import Config\n",
    )
    _replace(web, "from karu.routing", "from karu.rate import Throttle\nfrom karu.routing")
    _replace(
        web,
        "import greetings, not_found, welcome",
        "import (\n    dashboard,\n    email_verifications,\n    greetings,\n    not_found,\n"
        "    password_resets,\n    registrations,\n    sessions,\n    welcome,\n)",
    )

    assert_checks_pass(target)
