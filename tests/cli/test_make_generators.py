"""Round-5 DX regressions for F7: `make:*` generators produce idiomatic, checkable code."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from karu.scaffold import scaffold_app
from karu.scaffold._make_migration import create_migration_file, register_migration
from karu.scaffold._registry import append_entry

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_", "PYTEST_"))}
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300, check=False
    )


def _cli(target: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run([sys.executable, "main.py", *args], target)


def test_same_second_migrations_get_increasing_unique_stamps(tmp_path: Path) -> None:
    now = datetime(2026, 12, 20, 21, 56, 30)
    first, _ = create_migration_file(tmp_path, "create_quiz_questions", now=now)
    second, _ = create_migration_file(tmp_path, "create_quiz_attempts", now=now)
    assert first.name < second.name
    assert first.name[:15] != second.name[:15]
    with pytest.raises(FileExistsError):
        create_migration_file(tmp_path, "create_quiz_attempts", now=now)


def test_create_and_alter_migrations_are_inferred(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1)
    created, _ = create_migration_file(tmp_path, "create_posts_table", now=now)
    assert 'schema.create("posts"' in created.read_text(encoding="utf-8")
    altered, _ = create_migration_file(tmp_path, "add_slug_to_posts", now=now)
    text = altered.read_text(encoding="utf-8")
    assert 'schema.alter("posts"' in text
    assert 't.string("slug"' in text


def test_register_migration_appends_import_and_tuple_entry(tmp_path: Path) -> None:
    root = tmp_path
    migrations = root / "app" / "database" / "migrations"
    now = datetime(2026, 1, 1)
    _, full = create_migration_file(migrations, "create_posts", now=now)
    assert register_migration(migrations, full, "create_posts", root=root)
    _, full2 = create_migration_file(migrations, "create_tags", now=now)
    assert register_migration(migrations, full2, "create_tags", root=root)
    init = (migrations / "__init__.py").read_text(encoding="utf-8")
    assert f"from app.database.migrations.{full} import MIGRATION as CREATE_POSTS" in init
    assert "CREATE_POSTS,\n    CREATE_TAGS," in init


def _assert_checks_pass(target: Path) -> None:
    """The app's own tests, lint rules, format and types."""
    python = [sys.executable, "-m"]
    commands = [
        [*python, "pytest", "-q", "-p", "no:randomly"],
        [*python, "ruff", "check", "--no-cache", "."],
        [*python, "ruff", "format", "--check", "--no-cache", "."],
    ]
    ty = shutil.which("ty", path=str(Path(sys.executable).parent))
    if ty is not None:
        commands.append([ty, "check", "--python", sys.executable, "."])
    for command in commands:
        done = _run(command, target)
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]


def test_generators_produce_code_that_tests_lints_and_type_checks(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    steps = [
        ("make:model", "BlogPost", "-m", "-f"),
        ("make:migration", "add_slug_to_blog_posts"),
        ("make:handler", "BlogPosts"),
        ("make:test", "BlogPosts"),
        ("make:listener", "SendWelcomeEmail", "--event=UserRegistered"),
        ("make:command", "PruneDrafts"),
        ("make:command", "ArchiveDrafts"),
        ("make:seeder", "BlogPostSeeder"),
        ("make:job", "SendDigest"),
        ("make:job", "BuildReport"),
    ]
    outputs = []
    for step in steps:
        res = _cli(target, *step)
        assert res.returncode == 0, res.stdout + res.stderr
        outputs.append(res.stdout)
    joined = "\n".join(outputs)
    # Short, copyable, app-relative paths (never wrapped mid-name).
    assert "Created app/models/blog_post.py" in joined
    assert "Created tests/feature/test_blog_posts.py" in joined
    assert "Registered it in app/commands/__init__.py" in joined
    for rel in (
        "app/models/blog_post.py",
        "app/database/factories/blog_post_factory.py",
        "app/handlers/blog_posts.py",
        "app/listeners/send_welcome_email.py",
        "app/commands/prune_drafts.py",
        "app/database/seeders/blog_post_seeder.py",
        "app/database/factories/__init__.py",
    ):
        assert (target / rel).is_file(), rel
    assert not (target / "tests" / "__init__.py").exists()
    registry = (target / "app" / "database" / "migrations" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert "CREATE_BLOG_POSTS" in registry
    assert "ADD_SLUG_TO_BLOG_POSTS" in registry

    for rel, entry in (
        ("app/commands", "ArchiveDrafts(),"),
        ("app/commands", "PruneDrafts(),"),
        ("app/jobs", "BuildReport,"),
        ("app/jobs", "SendDigest,"),
        ("app/database/seeders", "BlogPostSeeder,"),
    ):
        assert entry in (target / rel / "__init__.py").read_text(encoding="utf-8"), entry
    listed = _cli(target, "list")
    assert "app:prune-drafts" in listed.stdout, listed.stdout + listed.stderr

    # The registered migrations actually run, in order.
    migrate = _cli(target, "migrate")
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert migrate.stdout.index("create_blog_posts") < migrate.stdout.index("add_slug")

    _assert_checks_pass(target)


@pytest.mark.parametrize("kind", ["inertia", "ssr"])
def test_a_module_made_by_generators_is_wired_and_passes_the_apps_checks(
    tmp_path: Path, kind: str
) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=kind == "ssr")
    users = [("make:model", "User", "-f")] if kind == "ssr" else []
    for step in (
        *users,
        ("make:model", "BlogPost", "-m", "-f"),
        ("make:model", "Zebra10"),
        ("make:model", "Zebra2"),
        ("make:policy", "BlogPost"),
        ("make:policy", "UserPolicy"),
        ("make:handler", "BlogPosts"),
        ("make:handler", "ApiBlogPosts"),
        ("make:event", "BlogPostPublished"),
        ("make:listener", "TellFollowers", "--event=BlogPostPublished"),
        ("make:listener", "CountDraft", "--event=BlogPostDrafted"),
        ("make:notification", "BlogPostIsOnlineForAllOfItsFollowers"),
        ("make:mail", "Newsletter"),
        ("make:workflow", "ReviewBlogPost"),
        ("make:workflow", "ArchiveBlogPost"),
    ):
        done = _cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr

    app = target / "app"
    models = (app / "models" / "__init__.py").read_text(encoding="utf-8")
    assert '__all__ = ["Base", "BlogPost", "User", "Zebra2", "Zebra10"]' in models
    policy = (app / "models" / "blog_post_policy.py").read_text(encoding="utf-8")
    assert "class BlogPostPolicy:" in policy
    listeners = (app / "listeners" / "__init__.py").read_text(encoding="utf-8")
    assert "(BlogPostPublished, tell_followers)," in listeners
    assert "(BlogPostDrafted, count_draft)," in listeners
    assert (app / "events" / "blog_post_drafted.py").is_file()
    workflows = (app / "workflows" / "__init__.py").read_text(encoding="utf-8")
    assert "ReviewBlogPost,\n    ArchiveBlogPost," in workflows
    handler = (app / "handlers" / "blog_posts.py").read_text(encoding="utf-8")
    page, name = {
        "inertia": ("resources/js/pages/BlogPosts/Index.tsx", '"BlogPosts/Index"'),
        "ssr": ("resources/views/pages/blog_posts/index.html", '"pages/blog_posts/index"'),
    }[kind]
    assert (target / page).is_file()
    assert name in handler
    assert "json_response" in (app / "handlers" / "api_blog_posts.py").read_text(encoding="utf-8")

    web = app / "routes" / "web.py"
    text = web.read_text(encoding="utf-8")
    text = text.replace("from app.handlers import ", "from app.handlers import blog_posts, ")
    text = text.replace(
        '.name("home")', '.name("home")\n    router.resource("blog-posts", blog_posts)', 1
    )
    web.write_text(text, encoding="utf-8")
    user = {"inertia": 'name="Ada", email="ada@example.com", password=""', "ssr": 'name="Ada"'}[
        kind
    ]
    (target / "tests" / "feature" / "test_blog_posts.py").write_text(
        f"""from karu.auth import check_ability
from karu.testing import TestClient

from app.database.factories.blog_post_factory import BlogPostFactory
from app.models import User
from app.models.blog_post_policy import BlogPostPolicy


async def test_the_page_is_served(client: TestClient) -> None:
    (await client.get("/blog-posts")).assert_ok()


async def test_a_new_policy_allows_nobody(client: TestClient) -> None:
    post = BlogPostFactory().make()
    user = User({user})
    assert not (await check_ability(BlogPostPolicy.update, post, user=user)).allowed
""",
        encoding="utf-8",
    )
    _assert_checks_pass(target)


def test_generators_say_what_is_missing(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    policy = _cli(target, "make:policy", "Post")
    assert policy.returncode == 1
    assert "make:model Post" in policy.stdout + policy.stderr
    listener = _cli(target, "make:listener", "Notify", "--event=karu.orm.Created")
    assert listener.returncode == 1
    assert "Invalid event" in listener.stdout + listener.stderr
    assert not (target / "app" / "listeners" / "notify.py").exists()
    assert _cli(target, "make:listener", "Notify", "--event=Import").returncode == 1
    (target / "app" / "events" / "joined.py").write_text("", encoding="utf-8")
    empty = _cli(target, "make:listener", "Notify", "--event=Joined")
    assert empty.returncode == 1
    assert "has no class Joined" in empty.stdout + empty.stderr


def test_generators_use_the_classes_an_app_has_wherever_they_are(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    app = target / "app"
    (app / "events" / "orders.py").write_text("class OrderPlaced: ...\n", encoding="utf-8")
    done = _cli(target, "make:listener", "NotifyBuyer", "--event=OrderPlaced")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (app / "events" / "order_placed.py").exists()
    listener = (app / "listeners" / "notify_buyer.py").read_text(encoding="utf-8")
    assert "from app.events.orders import OrderPlaced" in listener
    again = _cli(target, "make:listener", "NotifyBuyer", "--event=OrderPaid", "--force")
    assert "List it as" in again.stdout
    listed = (app / "listeners" / "__init__.py").read_text(encoding="utf-8")
    assert "OrderPaid" not in listed

    assert _cli(target, "make:model", "HTMLPage").returncode == 0
    assert _cli(target, "make:policy", "HtmlPage").returncode == 1
    assert _cli(target, "make:model", "Ability").returncode == 0
    assert _cli(target, "make:policy", "Ability").returncode == 0
    policy = _run([sys.executable, "-c", "import app.models.ability_policy"], target)
    assert policy.returncode == 0, policy.stderr


def test_classes_in_a_package_file_are_imported_from_the_package(tmp_path: Path) -> None:
    """``app.events.__init__`` would be a second copy, whose events reach no listener."""
    target = scaffold_app("demo", dest_dir=tmp_path)
    (target / "app/events/__init__.py").write_text(
        "from dataclasses import dataclass\n\n\n@dataclass(frozen=True)\nclass PostPublished: ...\n"
    )
    result = _cli(target, "make:listener", "TellReaders", "--event=PostPublished")
    assert result.returncode == 0, result.stdout + result.stderr
    for name in ("tell_readers", "__init__"):
        written = (target / f"app/listeners/{name}.py").read_text()
        assert "from app.events import PostPublished\n" in written


def test_handlers_follow_what_the_app_can_show(tmp_path: Path) -> None:
    api = scaffold_app("api", dest_dir=tmp_path, api=True)
    (api / "resources" / "views" / "emails").mkdir(parents=True)
    done = _cli(api, "make:handler", "BlogPosts")
    assert 'app/routes/api.py: router.get("/blog-posts", blog_posts.index)' in done.stdout
    assert "json_response" in (api / "app/handlers/blog_posts.py").read_text(encoding="utf-8")

    pages = scaffold_app("pages", dest_dir=tmp_path)
    (pages / "resources" / "js" / "hooks" / "useI18n.ts").unlink()
    assert _cli(pages, "make:handler", "iOSApps", "--dir=lib").returncode == 0
    assert '"IosApps/Index"' in (pages / "lib" / "ios_apps.py").read_text(encoding="utf-8")
    page = (pages / "resources/js/pages/IosApps/Index.tsx").read_text(encoding="utf-8")
    assert "useI18n" not in page


def test_generator_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    assert _cli(target, "make:handler", "Posts").returncode == 0
    again = _cli(target, "make:handler", "Posts")
    assert again.returncode == 1
    assert "--force" in again.stdout
    assert _cli(target, "make:handler", "Posts", "--force").returncode == 0
    dup = _cli(target, "make:migration", "create_things")
    assert dup.returncode == 0
    assert _cli(target, "make:migration", "create_things").returncode == 1


def test_apps_with_the_flat_layout_keep_their_folders(tmp_path: Path) -> None:
    """Apps created before ``app/database`` keep generating next to their existing code."""
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    app = target / "app"
    (app / "database" / "migrations").rename(app / "migrations")
    shutil.rmtree(app / "database")
    bootstrap = app / "bootstrap.py"
    text = bootstrap.read_text(encoding="utf-8")
    text = text.replace("from app.database.migrations", "from app.migrations")
    text = text.replace("from app.database.seeders import SEEDERS\n", "")
    bootstrap.write_text(text.replace("        seeders=SEEDERS,\n", ""), encoding="utf-8")

    for step in (("make:model", "Tag", "-m", "-f"), ("make:seeder", "TagSeeder")):
        res = _cli(target, *step)
        assert res.returncode == 0, res.stdout + res.stderr
    assert "Options(seeders=(TagSeeder,))" in res.stdout
    assert (app / "factories" / "tag_factory.py").is_file()
    assert (app / "seeders" / "tag_seeder.py").is_file()
    assert "CREATE_TAGS" in (app / "migrations" / "__init__.py").read_text(encoding="utf-8")
    assert not (app / "database").exists()
    assert _cli(target, "migrate").returncode == 0


def test_registry_entries_are_sorted_and_listed_once() -> None:
    text = "from __future__ import annotations\n\nJOBS: tuple[type, ...] = ()\n"
    for name, stem in (("Zip", "zip"), ("Audit", "audit"), ("Zip", "zip")):
        updated = append_entry(
            text, "JOBS", package="app.jobs", module=f"app.jobs.{stem}", name=name
        )
        assert updated is not None
        text = updated
    assert text == (
        "from __future__ import annotations\n\n"
        "from app.jobs.audit import Audit\nfrom app.jobs.zip import Zip\n\n"
        "JOBS: tuple[type, ...] = (\n    Zip,\n    Audit,\n)\n"
    )
    assert append_entry("JOBS = build()\n", "JOBS", package="a", module="a.b", name="B") is None
