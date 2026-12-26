"""Tests for Phase 8 bundled docs, starter agent skills, and v0.2.0 metadata."""

from __future__ import annotations

import inspect
import io
import itertools
import re
import textwrap
import tomllib
from pathlib import Path

import pytest
from rich.console import Console as RichConsole
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import orm
from karu.console.builtin import standalone_commands
from karu.console.runner import Console
from karu.docs import docs_dir, list_docs, read_doc
from karu.factory import Factory
from karu.inertia import defer, render
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Schema
from karu.seed import FunctionSeeder, seeder
from karu.web import Request, Response, json_response

pytestmark = pytest.mark.docs

REPO_ROOT = Path(__file__).resolve().parents[2]
STARTER_SKILLS_DIR = REPO_ROOT / "starter" / ".agents" / "skills"
TEMPLATE_SKILLS_DIR = (
    REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template" / ".agents" / "skills"
)
DOCS_DIR = REPO_ROOT / "packages" / "karu" / "src" / "karu" / "docs"
_PYTHON_FENCE_RE = re.compile(r"^( *)```python\n(.*?)^\1```", re.DOTALL | re.MULTILINE)

EXPECTED_DOCS = (
    "ai.md",
    "async-and-operations.md",
    "authentication.md",
    "cli-and-reference.md",
    "database-and-migrations.md",
    "deployment-and-observability.md",
    "documentation.md",
    "frontend-and-inertia.md",
    "getting-started.md",
    "http-and-routing.md",
    "integrations-and-io.md",
    "localization.md",
    "models-and-factories.md",
    "pwa.md",
    "realtime.md",
    "structure-and-config.md",
    "testing.md",
    "theming.md",
    "validation-and-security.md",
    "workflows.md",
)

EXPECTED_SKILLS = (
    "ai-agents",
    "building-modules",
    "building-packages",
    "database-and-models",
    "inertia-frontend",
    "queues-and-integrations",
    "realtime-and-broadcasting",
    "testing-karu-apps",
    "validation-and-auth",
    "views-and-localization",
    "writing-karu-apps",
)


def _read_pyproject_version(path: Path) -> str:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def test_version_is_consistent() -> None:
    expected = _read_pyproject_version(REPO_ROOT / "packages/karu/pyproject.toml")
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?", expected)
    assert karu.__version__ == expected
    optional = (
        "packages/karu-admin/pyproject.toml",
        "packages/karu-pages/pyproject.toml",
        "packages/karu-teams/pyproject.toml",
    )
    for rel in (
        "pyproject.toml",
        "packages/karu/pyproject.toml",
        *optional,
        "starter/pyproject.toml",
    ):
        assert _read_pyproject_version(REPO_ROOT / rel) == karu.__version__, rel
    for rel in optional:
        requires = tomllib.loads((REPO_ROOT / rel).read_text("utf-8"))["project"]["dependencies"]
        assert requires == [f"karu[db,i18n]=={karu.__version__}"], rel


@pytest.mark.parametrize("package", ["karu", "karu-admin", "karu-pages", "karu-teams"])
def test_package_license_and_pypi_metadata(package: str) -> None:
    root_license = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    pkg_license = (REPO_ROOT / "packages" / package / "LICENSE").read_text(encoding="utf-8")
    assert pkg_license == root_license

    data = tomllib.loads((REPO_ROOT / "packages" / package / "pyproject.toml").read_text("utf-8"))
    project = data["project"]
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert project["keywords"]
    assert project["classifiers"]
    assert not any(c.startswith("License ::") for c in project["classifiers"])
    for key in ("Homepage", "Repository", "Documentation", "Changelog", "Issues"):
        assert project["urls"][key].startswith("https://")


@pytest.mark.parametrize(
    ("requirement", "fixed_in"), [("python-multipart", "0.0.31"), ("aiosmtplib", "5.1.2")]
)
def test_the_oldest_allowed_version_has_the_security_fixes(requirement: str, fixed_in: str) -> None:
    data = tomllib.loads((REPO_ROOT / "packages/karu/pyproject.toml").read_text("utf-8"))
    project = data["project"]
    listed = [
        *project["dependencies"],
        *itertools.chain(*project["optional-dependencies"].values()),
    ]
    floors = [line.split(">=")[1] for line in listed if line.startswith(f"{requirement}>=")]
    assert floors
    for floor in floors:
        assert [int(n) for n in floor.split(".")] >= [int(n) for n in fixed_in.split(".")]


_OPTIONAL_EXTRA_ROOTS: tuple[str, ...] = (
    "sqlalchemy",
    "alembic",
    "psycopg",
    "aiosqlite",
    "redis",
    "aiosmtplib",
    "obstore",
    "opentelemetry",
    "faker",
    "croniter",
    "bcrypt",
    "authlib",
    "joserfc",
    "http_ece",
    "pydantic_ai",
)


def test_base_import_does_not_pull_optional_extras() -> None:
    """Importing base karu packages and CLI must succeed without optional extras."""
    import subprocess
    import sys

    script = (
        "import sys, karu, karu.app, karu.auth, karu.auth.via, karu.console.builtin, "
        "karu.feature, karu.inertia.live, karu.metrics, karu.middleware, "
        "karu.notification, karu.openapi, karu.pagination, karu.reverb, "
        "karu.search, karu.session, karu.session.middleware, "
        "karu.tracing, karu.web, karu.workflow; "
        "from karu.cli import main; "
        f"loaded = sorted(m for m in {_OPTIONAL_EXTRA_ROOTS!r} if m in sys.modules); "
        "assert not loaded, f'Optional extras eagerly imported: {loaded}'"
    )
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_base_runtime_works_with_optional_extras_blocked() -> None:
    """Base App, auth/session middleware, non-DB subsystems, and commands work without extras."""
    import subprocess
    import sys

    script = f"""
import asyncio, sys
from importlib.abc import MetaPathFinder

BLOCKED = frozenset({_OPTIONAL_EXTRA_ROOTS!r})

class BlockOptionalExtras(MetaPathFinder):
    def __init__(self, inner):
        self._inner = inner

    def find_spec(self, fullname, path, target=None):
        if fullname.split(".", 1)[0] in BLOCKED:
            return None
        for finder in self._inner:
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is not None:
                spec = find_spec(fullname, path, target)
                if spec is not None:
                    return spec
        return None

    def find_distributions(self, *args, **kwargs):
        for finder in self._inner:
            find_distributions = getattr(finder, "find_distributions", None)
            if find_distributions is not None:
                yield from find_distributions(*args, **kwargs)

sys.meta_path[:] = [BlockOptionalExtras(list(sys.meta_path))]

import karu
from karu.auth.via import via
from karu.config.models import AppConfig, Config
from karu.console.builtin import default_commands
from karu.crypt import generate_key
from karu.feature import FeatureManager, MemoryFeatureStore, RequireFeature
from karu.metrics import MetricsRegistry
from karu.notification import NotificationManager
from karu.openapi import OpenAPIConfig, generate_openapi
from karu.options import Options, Routes
from karu.search import MemorySearchEngine, SearchQuery
from karu.session import EncryptCookies, MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.tracing import RecordingTracer, start as start_span
from karu.web import Request, json_response
from karu.workflow import MemoryWorkflowStore

async def main() -> None:
    def web_routes(router):
        async def whoami(req: Request):
            return json_response({{"user": req.user()}})

        router.get("/whoami", whoami)

    def setup_mw(stacks):
        stacks.web.append(
            EncryptCookies(),
            StartSession(MemorySessionStore()),
            ValidateCSRFToken(),
            via(lambda _req: {{"id": 1}}),
        )

    feature_store = MemoryFeatureStore()
    search_engine = MemorySearchEngine()
    workflow_store = MemoryWorkflowStore()
    tracer = RecordingTracer()

    app = karu.App(
        Options(
            config=Config(
                app=AppConfig(env="testing", debug=True, key=karu.SecretStr(generate_key())),
            ),
            routes=Routes(web=web_routes),
            middleware=setup_mw,
            features={{"beta": True}},
            feature_store=feature_store,
            search_engine=search_engine,
            workflow_store=workflow_store,
            tracer=tracer,
        )
    )
    assert len(default_commands()) > 0

    # Exercise non-DB v0.2 subsystems with optional extras blocked
    fm = FeatureManager(store=feature_store, definitions={{"beta": True}})
    assert await fm.active("beta") is True
    assert RequireFeature("beta") is not None


    await search_engine.upsert("docs", [{{"id": "1", "title": "Karu"}}])
    found = await search_engine.search(SearchQuery(index="docs", query="karu"))
    assert found.total == 1

    wf_run = await workflow_store.create_run(run_id="r1", name="demo", payload={{}})
    assert wf_run.status == "pending"

    nm = NotificationManager(app)
    assert nm is not None

    reg = MetricsRegistry()
    reg.counter("base_requests_total", "Base requests").inc()
    assert "base_requests_total 1" in reg.render()

    async with tracer.start_span("base.op"):
        pass
    async with start_span("noop.outside_scope"):
        pass
    assert len(tracer.find("base.op")) == 1

    spec = generate_openapi(app, OpenAPIConfig(title="Base API"))
    assert "/whoami" in spec["paths"]

    async with TestClient(app) as client:
        resp = await client.get("/whoami")
        assert resp.status_code == 200, (resp.status_code, resp.text)
        assert resp.json() == {{"user": {{"id": 1}}}}

asyncio.run(main())
"""
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_bundled_docs_complete_and_linked() -> None:
    root = docs_dir()
    assert root.is_dir()

    docs = list_docs()
    assert docs == EXPECTED_DOCS

    for name in docs:
        content = read_doc(name)
        assert content.strip(), f"Bundled doc {name!r} is empty"

    index = read_doc("documentation.md")
    for name in docs:
        if name == "documentation.md":
            continue
        assert f"({name})" in index, f"documentation.md does not link {name!r}"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "documentation",
        "../README.md",
        "sub/documentation.md",
        "sub\\documentation.md",
        "..documentation.md",
        "doc\x00.md",
        "C:doc.md",
    ],
)
def test_read_doc_rejects_invalid_and_traversal_names(bad_name: str) -> None:
    with pytest.raises(ValueError):
        read_doc(bad_name)


def test_read_doc_missing_file_raises_file_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        read_doc("does-not-exist.md")


def test_starter_and_template_agent_skills_match_identically() -> None:
    starter_skills = tuple(sorted(p.name for p in STARTER_SKILLS_DIR.iterdir() if p.is_dir()))
    template_skills = tuple(sorted(p.name for p in TEMPLATE_SKILLS_DIR.iterdir() if p.is_dir()))
    assert starter_skills == EXPECTED_SKILLS
    assert template_skills == EXPECTED_SKILLS

    for skill in EXPECTED_SKILLS:
        starter_file = STARTER_SKILLS_DIR / skill / "SKILL.md"
        template_file = TEMPLATE_SKILLS_DIR / skill / "SKILL.md"
        assert starter_file.is_file()
        assert template_file.is_file()
        starter_text = starter_file.read_text(encoding="utf-8")
        template_text = template_file.read_text(encoding="utf-8")
        assert starter_text == template_text, f"Skill mismatch for {skill!r}"
        assert starter_text.startswith("---\n")
        assert f"name: {skill}\n" in starter_text
        assert "description:" in starter_text
        assert "karu.docs" in starter_text


async def test_karu_new_force_flag_forwarded_through_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[tuple[str, Path | None, bool]] = []

    def fake_scaffold(
        name: str, *, dest_dir: Path | None = None, force: bool = False, **_: object
    ) -> Path:
        captured.append((name, dest_dir, force))
        return tmp_path / name

    monkeypatch.setattr("karu.scaffold.commands.scaffold_app", fake_scaffold)

    buf = io.StringIO()
    rich_con = RichConsole(file=buf, force_terminal=False, no_color=True)
    runner = Console(console=rich_con, defaults=standalone_commands())

    exit_code = await runner.arun(["new", "demo", f"--dir={tmp_path}", "--force"])
    assert exit_code == 0, buf.getvalue()
    assert captured == [("demo", tmp_path, True)]


def test_docs_python_fenced_blocks_compile() -> None:
    compiled_count = 0
    for doc_path in sorted(DOCS_DIR.glob("*.md")):
        text = doc_path.read_text(encoding="utf-8")
        for idx, match in enumerate(_PYTHON_FENCE_RE.finditer(text), start=1):
            snippet = textwrap.dedent(match.group(2))
            label = f"{doc_path.name}#block-{idx}"
            try:
                compile(snippet, label, "exec")
            except SyntaxError:
                wrapped = "async def _karu_doc_check():\n" + textwrap.indent(snippet, "    ")
                compile(wrapped, label, "exec")
            compiled_count += 1
    assert compiled_count >= 10


@pytest.mark.docs
@pytest.mark.parametrize(
    "page", ["packages/karu-pages/README.md", "packages/karu/src/karu/docs/cli-and-reference.md"]
)
def test_page_builder_samples_do_not_open_it_to_every_account(page: str) -> None:
    text = (REPO_ROOT / page).read_text(encoding="utf-8")
    samples = [m[2] for m in _PYTHON_FENCE_RE.finditer(text) if "PagesPackage(" in m[2]]
    assert samples
    assert not any("anyone" in sample for sample in samples)


def test_documented_api_patterns_smoke() -> None:
    class Base(orm.Model, DeclarativeBase):
        pass

    class DocPost(orm.Timestamps, orm.SoftDeletes, Base):
        __tablename__ = "doc_smoke_posts"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        author_id: Mapped[int]
        title: Mapped[str]
        body: Mapped[str]
        secret_note: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
        meta: Mapped[dict[str, object]] = mapped_column(orm.Json, default_factory=dict)

    post = DocPost(author_id=1, title="a", body="b", secret_note="s")
    assert "secret_note" not in post.__karu_json__()
    assert {"created_at", "updated_at", "deleted_at"} <= set(DocPost.__table__.c.keys())

    async def up(s: Schema) -> None:
        await s.create("posts", lambda t: (t.id(), t.string("title"), t.timestamps_tz()))

    mig = Migration(name="m20260101_create_posts", up=up)
    assert mig.name == "m20260101_create_posts"
    assert mig.up is up

    router = Router()

    async def health(req: Request) -> Response:
        return json_response({"ok": True})

    def register_v1(v1: Router) -> None:
        v1.get("/health", health).name("health")

    router.prefix("/v1").name("api.v1.").group(register_v1)
    assert len(router.routes) == 1
    assert router.routes[0].uri == "/v1/health"
    assert router.routes[0].route_name == "api.v1.health"

    user_factory = Factory.for_model(
        DocPost, lambda f: {"author_id": 1, "title": f.name(), "body": "ok"}
    ).unique("title")
    assert user_factory._unique_fields == ("title",)

    async def seed_users(db: object) -> None:
        _ = db

    user_seeder = seeder("users", seed_users)
    assert isinstance(user_seeder, FunctionSeeder)
    assert user_seeder.name == "users"

    assert inspect.iscoroutinefunction(render)
    render_sig = inspect.signature(render)
    assert render_sig.parameters["request"].kind is inspect.Parameter.KEYWORD_ONLY
    deferred = defer(lambda: {"count": 1})
    assert deferred is not None


_BIN_RE = re.compile(r"(?:\.venv/bin/|uv run (?:--no-sync )?|^\s*)karu\s+([a-z][\w:-]*)", re.M)


def _starter_commands() -> set[str]:
    import os
    import subprocess
    import sys

    env = {**os.environ, "APP_KEY": "base64:" + "A" * 43 + "="}
    res = subprocess.run(
        [sys.executable, "main.py", "list"],
        cwd=REPO_ROOT / "starter",
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return set(re.findall(r"^\W*([a-z][\w:-]*)\s", res.stdout, re.M))


def test_documented_karu_binary_commands_exist() -> None:
    """Every `karu <cmd>` snippet in docs/templates must be a real standalone or app command."""
    doc_dirs = (
        Path(karu.__file__).parent / "docs",
        Path(karu.__file__).parent / "_starter_template",
    )
    files = [
        f
        for d in doc_dirs
        for f in d.rglob("*")
        if f.suffix in {".md", ".jinja", ".tmpl"} and f.is_file()
    ] + [p for p in (REPO_ROOT / "README.md", REPO_ROOT / "starter" / "README.md") if p.exists()]
    known = {c.name for c in standalone_commands()} | _starter_commands()
    bad: list[str] = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        for m in _BIN_RE.finditer(text):
            if m.group(1) not in known:
                bad.append(f"{f.name}:{text[: m.start()].count(chr(10)) + 1}: karu {m.group(1)}")
    assert not bad, f"documented `karu` commands that do not exist: {bad}"


def test_starter_entrypoint_exposes_app_commands_not_in_standalone_cli() -> None:
    """`python main.py list` exposes app commands; standalone `karu.cli list` does not."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "APP_KEY": "base64:" + "A" * 43 + "="}
    app = subprocess.run(
        [sys.executable, "main.py", "list"],
        cwd=REPO_ROOT / "starter",
        env=env,
        capture_output=True,
        text=True,
    )
    assert app.returncode == 0, app.stderr
    for cmd in ("queue:work", "schedule:work", "serve"):
        assert cmd in app.stdout
    standalone = subprocess.run(
        [sys.executable, "-m", "karu.cli", "list"], capture_output=True, text=True
    )
    assert standalone.returncode == 0, standalone.stderr
    assert "queue:work" not in standalone.stdout
