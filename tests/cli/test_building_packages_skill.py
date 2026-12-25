"""The package standard: its skill's example, and the check that packages run on themselves."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from scaffolded_apps import assert_checks_pass, run

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = [pytest.mark.docs, pytest.mark.timeout(600)]

SKILL = Path(__file__).parents[2] / "starter/.agents/skills/building-packages"
EXAMPLE = re.compile(r"^`([^`\n]+)`\n\n```(?:python|toml)\n(.*?)^```$", re.MULTILINE | re.DOTALL)


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """The example package of the skill."""
    for name, code in EXAMPLE.findall((SKILL / "example.md").read_text(encoding="utf-8")):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    (tmp_path / "src/karu_announcements/py.typed").touch()
    return tmp_path


def test_the_example_package_works(package: Path) -> None:
    assert len([*package.rglob("*.py")]) == 9
    assert_checks_pass(package)


BROKEN = """
class Tools:
    def register(self, r: Registrar) -> None:
        r.env.int_("LIMIT", 5)
        r.env.string("ANNOUNCEMENTS_TITLE")
        r.config.app.name
        r.commands(Publish())
        r.migrations(Migration(name="create_messages", up=_messages))
        r.api(lambda router: router.get("/messages", index).name("messages.index"))
        r.feature("banner", True)
        r.feature("announcements.banner", True)
        r.channel("announcements.{id}", _nobody)
        r.channel("private-announcements.{id}", _nobody)
        r.web(lambda router: router.redirect("/old", "/new").name("home"))
        r.ticks(Tick("cleanup", 60, _nothing), Tick("announcements.cleanup", 60, _nothing))
        r.jobs(Send, SendNamed)
        r.workflow(Sync)
        r.on_startup(_read_own_table)
"""


def test_the_check_names_everything_that_differs(package: Path) -> None:
    root = package / "src/karu_announcements"
    (root / "py.typed").unlink()
    (root / "tools.py").write_text(
        "from karu import Registrar, db\n"
        "from karu.migrate import Migration\n"
        "from karu.queue import job\n"
        "from karu.task import Tick\n"
        "from karu.workflow import Workflow\n"
        "async def index(request): ...\n"
        "def _nobody(user): return False\n"
        "class Publish:\n    name = 'publish'\n    description = ''\n"
        "    async def handle(self, c): return 0\n"
        "def _users(t):\n    t.id()\n"
        "def _define(t):\n    t.id()\n    t.foreign_id('user_id')\n"
        "    t.foreign('user_id', 'users')\n"
        "async def _messages(schema):\n"
        "    await schema.create('messages', _define)\n"
        "    await db.table('messages').get()\n"
        "async def _read_own_table(): await db.table('messages').get()\n"
        "async def _nothing(): ...\n"
        "@job\nasync def Send(): ...\n"
        "@job(name='send')\nasync def SendNamed(): ...\n"
        "class Sync(Workflow):\n    async def run(self, ctx, payload): ...\n" + BROKEN,
        encoding="utf-8",
    )
    (package / "tests/test_package.py").write_text(
        "from karu.testing.contracts import contract_package\n"
        "from karu_announcements.tools import Tools\n"
        "async def test_it(): await contract_package(Tools())\n",
        encoding="utf-8",
    )
    done = run([sys.executable, "-m", "pytest", "-q"], package)
    assert done.returncode == 1
    found = re.findall(r"^E +- (.*)$", done.stdout, re.MULTILINE)
    for start in (
        "name the class AnnouncementsPackage, not Tools",
        "export Tools from karu_announcements/__init__.py",
        "make Tools a dataclass(frozen=True, slots=True)",
        "add an empty karu_announcements/py.typed",
        "start the setting LIMIT with ANNOUNCEMENTS_",
        "start the name of the command 'publish'",
        "start the name of the feature 'banner'",
        "name the channel 'announcements.{id}' like",
        "name the migration 'create_messages' like",
        "name the route /messages like",
        "name the route /old like",
        "start the name of the tick 'cleanup'",
        "start the name of the job 'send'",
        "start the name of the workflow 'Sync'",
        "start the name of the table 'messages'",
        "drop the foreign key from 'messages' to 'users'",
    ):
        assert len([line for line in found if line.startswith(start)]) == 1, (start, done.stdout)
    assert len(found) == 16, found
