"""The module standard: its skill's examples, and the check that apps run on themselves."""

from __future__ import annotations

import re
import shlex
import shutil
import sys
from pathlib import Path

import pytest
from scaffolded_apps import assert_checks_pass, cli, run

from app.bootstrap import create_options
from karu import App
from karu.scaffold import scaffold_app
from karu.testing.contracts import contract_app_structure

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)

SKILL = Path(__file__).parents[2] / "starter/.agents/skills/building-modules"
EXAMPLE = re.compile(r"^`([^`\n]+)`\n\n```(?:python|tsx)\n(.*?)^```$", re.MULTILINE | re.DOTALL)


def _snippet(text: str, intro: str) -> str:
    return text.split(intro, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


@pytest.mark.docs
def test_the_example_module_works_in_a_new_app(tmp_path: Path) -> None:
    text = (SKILL / "examples.md").read_text(encoding="utf-8")
    target = scaffold_app("demo", dest_dir=tmp_path)
    commands = re.findall(r"^uv run python main\.py (make:.*)$", text, re.MULTILINE)
    assert len(commands) == 13
    for command in commands:
        done = cli(target, *shlex.split(command))
        assert done.returncode == 0, done.stdout + done.stderr

    examples = EXAMPLE.findall(text)
    assert len(examples) == 18
    for name, code in examples:
        if "<time>" in name:
            (path,) = target.glob(name.replace("<time>", "*"))
            code = code.replace(name.rpartition("/")[2].removesuffix(".py"), path.stem)
        else:
            path = target / name
        assert path.is_file() or "/actions/" in name, f"the commands did not make {name}"
        path.write_text(code, encoding="utf-8")

    shutil.rmtree(target / "resources/js/pages/PublishedPosts")  # as the example says
    web = target / "app/routes/web.py"
    routes = web.read_text(encoding="utf-8").split("def _web_routes", 1)[0]
    routes = routes.replace(
        "greetings, not_found,", "greetings, not_found, posts, published_posts,"
    )
    routes = routes.replace(
        "from karu.config import Config",
        "from karu.auth import Authenticate\nfrom karu.config import Config",
    )
    web.write_text(routes + _snippet(text, "In `app/routes/web.py`"), encoding="utf-8")
    api = target / "app/routes/api.py"
    routes = api.read_text(encoding="utf-8").replace("import ping", "import api_posts, ping")
    api.write_text(routes + _snippet(text, "In `app/routes/api.py`"), encoding="utf-8")

    assert_checks_pass(target)


@pytest.mark.parametrize("kind", ["react", "ssr", "api"])
def test_every_kind_of_new_app_has_the_standards_and_follows_them(
    tmp_path: Path, kind: str
) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=kind == "api", ssr=kind == "ssr")
    agents = (target / "AGENTS.md").read_text(encoding="utf-8")
    assert "{{" not in agents
    assert "building-modules" in agents
    assert (target / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    assert (target / ".agents/skills/building-modules/examples.md").is_file()
    for shared_skill in ("ai-agents", "realtime-and-broadcasting", "views-and-localization"):
        assert (target / ".agents/skills" / shared_skill / "SKILL.md").is_file()
    assert (target / ".agents/skills/inertia-frontend").is_dir() == (kind == "react")
    assert ("inertia-frontend" in agents) == (kind == "react")
    assert ("pnpm" in agents) == (kind == "react")
    assert_checks_pass(target)


def test_an_exemption_that_hides_nothing_is_reported() -> None:
    with pytest.raises(AssertionError, match=r"app/services\.py: remove it from exempt"):
        contract_app_structure(App(create_options()), exempt=["app/services.py"])


def test_the_starter_passes_its_own_tests() -> None:
    """Its standards check is one of them."""
    done = run([sys.executable, "-m", "pytest"], SKILL.parents[2])
    assert done.returncode == 0, done.stdout + done.stderr


BROKEN = {
    "app/actions/import_posts.py": "import a_package_that_is_missing",
    "app/events/post_read.py": (
        "from app.events.example_event import ExampleEvent\nclass PostRead(ExampleEvent): ..."
    ),
    "app/utils.py": "",
    "app/helpers/text.py": "",
    "app/actions/send_report.py": "def send_report() -> None: ...",
    "app/agents/helper.py": "",
    "app/commands/clean_up.py": "class CleanUp:\n    async def handle(self): ...",
    "app/commands/tidy.py": "",
    "app/database/factories/post.py": "",
    "app/database/migrations/create_posts.py": "",
    "app/database/migrations/m20270101000000_create_posts.py": "MIGRATION = None",
    "app/database/seeders/post_seeder.py": "",
    "app/events/post_seen.py": (
        "from dataclasses import dataclass\n@dataclass\nclass PostSeen: ..."
    ),
    "app/handlers/drafts.py": (
        "from karu import inertia\nfrom karu.view import view\n"
        "async def index(request):\n    return await inertia.render('Drafts/Index')\n"
        "async def show(request, draft):\n    return view('pages/drafts/show')\n"
        "async def publish(request): ..."
    ),
    "app/handlers/empty.py": "",
    "app/jobs/count_posts.py": "class CountPosts:\n    async def handle(self): ...",
    "app/jobs/sum_posts.py": "",
    "app/listeners/log_post.py": "async def log_post(event): ...",
    "app/listeners/tell.py": "def tell(): ...",
    "app/mails/digest.py": "class Digest: ...",
    "app/models/post.py": "class Post: ...",
    "app/models/post_policy.py": "class PostPolicy: ...",
    "app/notifications/hello.py": "class Hello: ...",
    "app/routes/admin.py": "",
    "app/workflows/review.py": "class Review: ...",
    "app/blocks/quote.py": "Quote = object()",
    "app/models/comment_policy.py": (
        "from karu import auth\n"
        "class CommentPolicy:\n"
        "    update = auth.Ability(lambda user, row: False, name='comment.update')"
    ),
    "resources/js/pages/Old/Index.tsx": "export default function Old() { return null; }",
    "resources/views/pages/old/index.html": "old",
}


RIGHT = {
    "app/roles.py": "MEMBER = 'member'",
    "app/actions/tidy_up.py": "def _tidy_up() -> None: ...\nasync def tidy_up() -> None: ...",
    "app/models/refund_policy.py": (
        "from karu import orm\nfrom sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column\n"
        "class _Base(orm.Model, DeclarativeBase): ...\n"
        "class RefundPolicy(_Base):\n    __tablename__ = 'refund_policies'\n"
        "    id: Mapped[int] = mapped_column(primary_key=True)"
    ),
    "app/models/__init__.py": "__all__ = ['RefundPolicy']",
    # A function and the class that it returns.
    "app/actions/api_principal.py": (
        "class ApiPrincipal: ...\n"
        "async def api_principal() -> ApiPrincipal:\n    return ApiPrincipal()"
    ),
    "app/blocks/banner.py": "def banner() -> None: ...\nBanner = object()",
    "app/actions/use_banner.py": (
        "from app.blocks.banner import Banner\nasync def use_banner() -> object:\n    return Banner"
    ),
    # A part of a page, and the page that Karu renders for errors.
    "resources/js/pages/Error.tsx": "export default function Error() { return null; }",
    "resources/js/pages/Posts/_Row.tsx": "export default function Row() { return null; }",
    "resources/js/pages/Posts/Index.tsx": 'import Row from "./_Row";\nexport default Row;',
    "app/actions/show_posts.py": "async def show_posts() -> str:\n    return 'Posts/Index'",
    "resources/js/pages/Posts/Index.stories.tsx": "export default {};",
    "resources/js/pages/Posts/__tests__/render.tsx": "export default {};",
    "resources/views/partials/nav.jinja": '{% include "pages/posts/intro.html" %}',
    "resources/views/pages/posts/intro.html": "intro",
    "resources/views/pages/posts/_row.html": "row",
    "resources/views/pages/posts/list.html": '{% include "pages/posts/_row.html" %}',
    "app/actions/list_posts.py": "async def list_posts() -> str:\n    return 'pages.posts.list'",
}


def test_the_check_names_every_file_that_differs(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for name, code in (BROKEN | RIGHT).items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    done = run([sys.executable, "-m", "pytest", "-q", "tests/test_standards.py"], target)
    assert done.returncode == 1
    found = dict[str, str]()
    for path, advice in re.findall(r"E +- (\S+): (.*)", done.stdout):
        found[path] = f"{found.get(path, '')}{advice}\n"
    tests = {"tests/feature/test_drafts.py", "tests/feature/test_empty.py"}
    assert found.keys() == BROKEN.keys() | tests, done.stdout
    assert "ModuleNotFoundError" in found["app/actions/import_posts.py"]
    drafts = found["app/handlers/drafts.py"]
    assert "not publish; use a sub-resource" in drafts
    assert "no route leads to index" in drafts
    assert "async def show(request: Request) -> Response" in drafts
    assert "missing: resources/js/pages/Drafts/Index.tsx" in drafts
    assert "missing: resources/views/pages/drafts/show.html" in drafts
    assert "in COMMANDS" in found["app/commands/clean_up.py"]
    assert "in JOBS" in found["app/jobs/count_posts.py"]
    assert "in LISTENERS" in found["app/listeners/log_post.py"]
    assert "def tell(event: <Event>) -> None" in found["app/listeners/tell.py"]


def test_contract_app_structure_accepts_synchronous_listener(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    (target / "app/listeners/count_example_event.py").write_text(
        "from app.events.example_event import ExampleEvent\n\n"
        "def count_example_event(event: ExampleEvent) -> None:\n"
        "    del event\n",
        encoding="utf-8",
    )
    (target / "app/listeners/__init__.py").write_text(
        "from collections.abc import Callable\n"
        "from typing import Any\n\n"
        "from app.events.example_event import ExampleEvent\n"
        "from app.listeners.count_example_event import count_example_event\n"
        "from app.listeners.log_example_event import log_example_event\n\n"
        "LISTENERS: tuple[tuple[type, Callable[..., Any]], ...] = (\n"
        "    (ExampleEvent, log_example_event),\n"
        "    (ExampleEvent, count_example_event),\n"
        ")\n\n"
        '__all__ = ["LISTENERS"]\n',
        encoding="utf-8",
    )
    done = run([sys.executable, "-m", "pytest", "-q", "tests/test_standards.py"], target)
    assert done.returncode == 0, done.stdout + done.stderr

    # A generator function in app/listeners/ is rejected because Dispatcher never iterates it.
    (target / "app/listeners/count_example_event.py").write_text(
        "from collections.abc import Iterator\n"
        "from app.events.example_event import ExampleEvent\n\n"
        "def count_example_event(event: ExampleEvent) -> Iterator[None]:\n"
        "    yield None\n",
        encoding="utf-8",
    )
    bad = run([sys.executable, "-m", "pytest", "-q", "tests/test_standards.py"], target)
    assert bad.returncode != 0
    assert "count_example_event.py" in bad.stdout + bad.stderr

    (target / "app/listeners/count_example_event.py").write_text(
        "from collections.abc import AsyncIterator\n"
        "from app.events.example_event import ExampleEvent\n\n"
        "async def count_example_event(event: ExampleEvent) -> AsyncIterator[None]:\n"
        "    yield None\n",
        encoding="utf-8",
    )
    bad_async = run([sys.executable, "-m", "pytest", "-q", "tests/test_standards.py"], target)
    assert bad_async.returncode != 0
    assert "count_example_event.py" in bad_async.stdout + bad_async.stderr
