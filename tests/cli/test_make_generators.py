"""Round-5 DX regressions for F7: `make:*` generators produce idiomatic, checkable code."""

from __future__ import annotations

import shutil
import sys
from datetime import datetime
from pathlib import Path

import pytest
from scaffolded_apps import assert_checks_pass, cli, run

from karu.auth import Authenticate, RequireTokenScopes, RequireVerifiedEmail, api_token, via
from karu.rate import Throttle
from karu.scaffold import scaffold_app
from karu.scaffold._fields import Field
from karu.scaffold._make_migration import create_migration_file, register_migration
from karu.scaffold._make_test import sign_in_of
from karu.scaffold._registry import append_entry

# These tests start several programs one after another, which takes long on a slow machine.
pytestmark = pytest.mark.timeout(600)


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
        res = cli(target, *step)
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
    listed = cli(target, "list")
    assert "app:prune-drafts" in listed.stdout, listed.stdout + listed.stderr

    api = target / "app" / "routes" / "api.py"
    text = api.read_text(encoding="utf-8").replace("import current", "import blog_posts, current")
    text += '    router.get("/blog-posts", blog_posts.index).name("api.blog-posts.index")\n'
    api.write_text(text, encoding="utf-8")

    # The registered migrations actually run, in order.
    migrate = cli(target, "migrate")
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert migrate.stdout.index("create_blog_posts") < migrate.stdout.index("add_slug")

    assert_checks_pass(target)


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
        ("make:test", "ApiBlogPosts"),
        ("make:event", "BlogPostPublished"),
        ("make:listener", "TellFollowers", "--event=BlogPostPublished"),
        ("make:listener", "CountDraft", "--event=BlogPostDrafted"),
        ("make:notification", "BlogPostIsOnlineForAllOfItsFollowers"),
        ("make:mail", "Newsletter"),
        ("make:workflow", "ReviewBlogPost"),
        ("make:workflow", "ArchiveBlogPost"),
    ):
        done = cli(target, *step)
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

    bootstrap = app / "bootstrap.py"
    text = bootstrap.read_text(encoding="utf-8")
    text = text.replace("Services\n", "Services\nfrom app.workflows import WORKFLOWS\n", 1)
    text = text.replace("jobs=JOBS,", "jobs=JOBS,\n        workflows=WORKFLOWS,")
    bootstrap.write_text(text, encoding="utf-8")
    web = app / "routes" / "web.py"
    text = web.read_text(encoding="utf-8")
    text = text.replace(
        "from app.handlers import ", "from app.handlers import api_blog_posts, blog_posts, "
    )
    text = text.replace(
        '.name("home")',
        '.name("home")\n    router.resource("blog-posts", blog_posts, only=["index"])'
        '\n    router.get("/api/blog-posts", api_blog_posts.index)',
        1,
    )
    web.write_text(text, encoding="utf-8")
    (target / "tests" / "feature" / "test_blog_posts.py").write_text(
        """from karu.auth import check_ability
from karu.testing import TestClient

from app.database.factories.blog_post_factory import BlogPostFactory
from app.models import User
from app.models.blog_post_policy import BlogPostPolicy


async def test_the_page_is_served(client: TestClient) -> None:
    (await client.get("/blog-posts")).assert_ok()


async def test_a_new_policy_allows_nobody(client: TestClient) -> None:
    post = BlogPostFactory().make()
    user = User(name="Ada", email="ada@example.com", password="")
    assert not (await check_ability(BlogPostPolicy.update, post, user=user)).allowed
""",
        encoding="utf-8",
    )
    (app / "actions" / "may_update.py").write_text(
        """\"\"\"Who may change what.\"\"\"

from __future__ import annotations

from karu import auth

from app.models.blog_post import BlogPost
from app.models.blog_post_policy import BlogPostPolicy
from app.models.user import User
from app.models.user_policy import UserPolicy


async def may_update(post: BlogPost, other: User) -> None:
    await auth.authorize(BlogPostPolicy.update, post)
    await auth.authorize(UserPolicy.update, other)
""",
        encoding="utf-8",
    )
    assert_checks_pass(target)


def test_generators_say_what_is_missing(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    policy = cli(target, "make:policy", "Post")
    assert policy.returncode == 1
    assert "make:model Post" in policy.stdout + policy.stderr
    listener = cli(target, "make:listener", "Notify", "--event=karu.orm.Created")
    assert listener.returncode == 1
    assert "Invalid event" in listener.stdout + listener.stderr
    assert not (target / "app" / "listeners" / "notify.py").exists()
    assert cli(target, "make:listener", "Notify", "--event=Import").returncode == 1
    (target / "app" / "events" / "joined.py").write_text("", encoding="utf-8")
    empty = cli(target, "make:listener", "Notify", "--event=Joined")
    assert empty.returncode == 1
    assert "has no class Joined" in empty.stdout + empty.stderr


def test_generators_use_the_classes_an_app_has_wherever_they_are(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    app = target / "app"
    (app / "events" / "orders.py").write_text("class OrderPlaced: ...\n", encoding="utf-8")
    done = cli(target, "make:listener", "NotifyBuyer", "--event=OrderPlaced")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (app / "events" / "order_placed.py").exists()
    listener = (app / "listeners" / "notify_buyer.py").read_text(encoding="utf-8")
    assert "from app.events.orders import OrderPlaced" in listener
    again = cli(target, "make:listener", "NotifyBuyer", "--event=OrderPaid", "--force")
    assert "List it as" in again.stdout
    listed = (app / "listeners" / "__init__.py").read_text(encoding="utf-8")
    assert "OrderPaid" not in listed

    assert cli(target, "make:model", "HTMLPage").returncode == 0
    assert cli(target, "make:policy", "HtmlPage").returncode == 1
    assert cli(target, "make:model", "Ability").returncode == 0
    assert cli(target, "make:policy", "Ability").returncode == 0
    policy = run([sys.executable, "-c", "import app.models.ability_policy"], target)
    assert policy.returncode == 0, policy.stderr


def test_classes_in_a_package_file_are_imported_from_the_package(tmp_path: Path) -> None:
    """``app.events.__init__`` would be a second copy, whose events reach no listener."""
    target = scaffold_app("demo", dest_dir=tmp_path)
    (target / "app/events/__init__.py").write_text(
        "from dataclasses import dataclass\n\n\n@dataclass(frozen=True)\nclass PostPublished: ...\n"
    )
    result = cli(target, "make:listener", "TellReaders", "--event=PostPublished")
    assert result.returncode == 0, result.stdout + result.stderr
    for name in ("tell_readers", "__init__"):
        written = (target / f"app/listeners/{name}.py").read_text()
        assert "from app.events import PostPublished\n" in written


def test_fields_reach_the_model_the_migration_and_the_factory(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    fields = (
        "author:User editor:User? parent:Post? title subtitle:string? body:text price:decimal "
        "weight:float serial:bigint starts_on published_at is_open views_count "
        "starts_at ends_at opens_at:time closes_at:time ends_on status weekday:int"
    )
    for step in (
        ("make:model", "Post", *fields.split(), "-m", "-f"),
        ("make:model", "Tag", "slug", "-m", "-f"),
        ("make:model", "OrganizationMembership", "name", "-m", "--table=memberships"),
        (
            "make:model",
            "Invitation",
            "organization_membership:OrganizationMembership?",
            "second_membership:OrganizationMembership",
            "post:Post",
            "-m",
            "-f",
        ),
        ("make:model", "Page", "above:Page?", "--table=wiki_pages", "-m"),
        ("make:migration", "add_note_and_seen_at_to_tags"),
        ("make:migration", "add_owner_to_tags", "owner:User"),
        ("make:migration", "add_from_and_class_to_users"),
    ):
        done = cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr
    (target / "tests/feature/test_post_model.py").write_text(
        """import pytest
from karu.db import ForeignKeyViolationError
from karu.testing import TestClient

from app.database.factories.post_factory import PostFactory
from app.database.factories.tag_factory import TagFactory
from app.database.factories.user_factory import UserFactory


async def test_rows_can_be_saved(client: TestClient) -> None:
    async with client.refresh_database():
        first = await PostFactory().for_parent(UserFactory(), relation="author").create()
        second = await PostFactory().create(author_id=first.author_id, parent_id=first.id)
        assert second.parent_id == first.id
        assert first.ends_at > first.starts_at and first.ends_on > first.starts_on
        assert first.closes_at > first.opens_at
        assert first.status == "draft" and 0 <= first.weekday <= 6
        with pytest.raises(ForeignKeyViolationError):  # its posts need the author
            await client.app.db.table("users").where("id", first.author_id).delete()
        assert (await TagFactory().create()).slug
""",
        encoding="utf-8",
    )
    assert_checks_pass(target)
    post = (target / "app/models/post.py").read_text(encoding="utf-8")
    assert "title: Mapped[str] = mapped_column(String(255))" in post
    assert "opens_at: Mapped[time]\n" in post
    migration = next((target / "app/database/migrations").glob("*_create_posts.py")).read_text()
    assert 't.time("opens_at")' in migration
    assert 'on_delete="restrict"' in migration and 'on_delete="set null"' in migration
    assert "cascade" not in migration
    pages = (target / "app/models/page.py").read_text(encoding="utf-8")
    assert 'ForeignKey("wiki_pages.id")' in pages
    found = next((target / "app/database/migrations").glob("*_seen_at_to_tags.py")).read_text()
    assert 't.string("note", 255).nullable()' in found
    assert 't.timestamp_tz("seen_at").nullable()' in found


@pytest.mark.parametrize(
    ("field", "advice"),
    [
        ("title:strin", "Unknown type 'strin' of title"),
        ("Title", "write name:type"),
        ("id:int", "'id' already means something else"),
        ("class", "'class' already means something else"),
        ("relationship:string?", "'relationship' already means something else"),
        ("date:date?", "'date' already means something else"),
        ("metadata:json", "'metadata' is reserved by SQLAlchemy DeclarativeBase"),
        ("registry:string", "'registry' is reserved by SQLAlchemy DeclarativeBase"),
        ("owner:Team", "make:model Team"),
        ("name", "The field 'name' is there twice"),
    ],
)
def test_wrong_fields_are_refused(tmp_path: Path, field: str, advice: str) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    done = cli(target, "make:model", "Post", "name", field)
    assert done.returncode == 1
    assert advice in " ".join((done.stdout + done.stderr).split())
    assert not (target / "app/models/post.py").exists()


def test_a_relation_follows_the_table_and_the_key_of_its_model(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    model = target / "app/models/account.py"
    assert cli(target, "make:model", "Account").returncode == 0
    source = model.read_text(encoding="utf-8")
    key = "    id: Mapped[int] = mapped_column(primary_key=True, init=False)\n"
    for base, python, column in (
        ("Uuid7Key", "UUID", "uuid"),
        ("UlidKey", "str", "ulid"),
    ):
        changed = source.replace(key, "").replace("(orm.", f"(orm.{base}, orm.")
        model.write_text(changed.replace('"accounts"', '"ledger"'), encoding="utf-8")
        done = cli(target, "make:model", f"{column.title()}Order", "account:Account", "-m")
        assert done.returncode == 0, done.stdout + done.stderr
        written = (target / f"app/models/{column}_order.py").read_text(encoding="utf-8")
        assert f'account_id: Mapped[{python}] = mapped_column(ForeignKey("ledger.id"))' in written
        (path,) = (target / "app/database/migrations").glob(f"*_create_{column}_orders.py")
        assert f't.{column}("account_id").index().constrained("ledger"' in path.read_text()
    model.write_text(source.replace(key, key.replace("int", "bytes")), encoding="utf-8")
    done = cli(target, "make:model", "Refund", "account:Account")
    assert done.returncode == 1
    assert "write the relation by hand" in " ".join((done.stdout + done.stderr).split())


def test_a_relation_finds_its_model_from_another_folder(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    folder = "--dir=app/billing/models"
    for step in (("Bill", "payer:User", folder), ("Line", "bill:Bill", folder)):
        done = cli(target, "make:model", *step)
        assert done.returncode == 0, done.stdout + done.stderr
    models = target / "app/billing/models"
    assert "from app.models.user import User" in (models / "bill.py").read_text(encoding="utf-8")
    line = (models / "line.py").read_text(encoding="utf-8")
    assert "from app.billing.models.bill import Bill" in line
    for step in (
        ("make:migration", "add_bill_to_users", "bill:Bill"),
        ("make:model", "Loose", "--dir=.", "-f"),
    ):
        done = cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr
    # app/models can't import from a folder that imports app/models.
    assert cli(target, "make:model", "Receipt", "bill:Bill").returncode == 1
    (factory,) = target.rglob("loose_factory.py")
    assert "from loose import Loose" in factory.read_text(encoding="utf-8")


def test_a_long_required_field_stays_valid_python() -> None:
    line = Field("a" * 90, "string").model()
    compile(f"class Post:\n{line}", "post.py", "exec")


def test_a_migration_name_gives_usable_columns_once(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    done = cli(target, "make:migration", "add_2fa_to_users")
    assert done.returncode == 1
    assert "Invalid column '2fa'" in done.stdout + done.stderr
    assert cli(target, "make:migration", "add_note_and_note_to_users").returncode == 0
    (path,) = (target / "app/database/migrations").glob("*_note_to_users.py")
    assert path.read_text(encoding="utf-8").count('t.string("note"') == 1


def test_make_workflow_says_what_a_workflow_needs(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for step in (("Usual",), ("Elsewhere", "--dir=app/flows")):
        done = cli(target, "make:workflow", *step)
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode == 0, said
        assert "create_queue_tables(schema)" in said
        assert "QUEUE_DRIVER=redis, or database with a migration" in said


def test_a_created_table_has_its_own_columns_once(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    done = cli(target, "make:migration", "create_posts", "title", "created_at")
    assert done.returncode == 1
    assert "'created_at' already means something else" in done.stdout + done.stderr


def test_handlers_follow_what_the_app_can_show(tmp_path: Path) -> None:
    api = scaffold_app("api", dest_dir=tmp_path, api=True)
    (api / "resources" / "views" / "emails").mkdir(parents=True)
    done = cli(api, "make:handler", "BlogPosts")
    assert 'app/routes/api.py: router.get("/blog-posts", blog_posts.index)' in done.stdout
    assert "json_response" in (api / "app/handlers/blog_posts.py").read_text(encoding="utf-8")

    pages = scaffold_app("pages", dest_dir=tmp_path)
    (pages / "resources" / "js" / "hooks" / "useI18n.ts").unlink()
    assert cli(pages, "make:handler", "iOSApps", "--dir=lib").returncode == 0
    assert '"IosApps/Index"' in (pages / "lib" / "ios_apps.py").read_text(encoding="utf-8")
    page = (pages / "resources/js/pages/IosApps/Index.tsx").read_text(encoding="utf-8")
    assert "useI18n" not in page

    snake_api = cli(pages, "make:handler", "api_projects")
    assert snake_api.returncode == 0, snake_api.stdout + snake_api.stderr
    assert "Then test it: make:test ApiProjects" in snake_api.stdout
    assert "Api_projects" not in snake_api.stdout


def test_make_model_hides_password_and_queued_listeners_type_check(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    done = cli(
        target,
        "make:model",
        "Account",
        "password",
        "password_hash:string?",
        "api_password:text",
        "has_password",
        "customer_email",
        "-f",
    )
    assert done.returncode == 0, done.stdout + done.stderr

    model = (target / "app/models/account.py").read_text(encoding="utf-8")
    assert "password: Mapped[str] = mapped_column(String(255), info=orm.HIDDEN)" in model
    assert "password_hash: Mapped[str | None] = mapped_column(" in model
    assert "String(255), info=orm.HIDDEN, default=None" in model
    assert "api_password: Mapped[str] = mapped_column(info=orm.HIDDEN)" in model
    assert "    has_password: Mapped[bool]\n" in model

    factory_path = target / "app/database/factories/account_factory.py"
    factory = factory_path.read_text(encoding="utf-8")
    assert '"customer_email": fake.email()' in factory
    # Factories ignore Ruff S105/S106 so test password helpers lint cleanly.
    factory_path.write_text(
        factory + '\n    DEFAULT_PASSWORD = "test-password-123"\n',
        encoding="utf-8",
    )

    # LISTENERS accepts ListenerRegistration entries without a ty error.
    listeners_path = target / "app/listeners/__init__.py"
    listeners = listeners_path.read_text(encoding="utf-8").replace(
        "((ExampleEvent, log_example_event),)",
        "(\n    (ExampleEvent, log_example_event),\n"
        "    ListenerRegistration(ExampleEvent, log_example_event, queued=True),\n)",
    )
    listeners_path.write_text(listeners, encoding="utf-8")

    assert_checks_pass(target)


def test_generator_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    assert cli(target, "make:handler", "Posts").returncode == 0
    again = cli(target, "make:handler", "Posts")
    assert again.returncode == 1
    assert "--force" in again.stdout
    assert cli(target, "make:handler", "Posts", "--force").returncode == 0
    dup = cli(target, "make:migration", "create_things")
    assert dup.returncode == 0
    assert cli(target, "make:migration", "create_things").returncode == 1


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
    listed = app / "migrations" / "__init__.py"
    text = listed.read_text(encoding="utf-8").replace("app.database.migrations", "app.migrations")
    listed.write_text(text, encoding="utf-8")

    for step in (("make:model", "Tag", "-m", "-f"), ("make:seeder", "TagSeeder")):
        res = cli(target, *step)
        assert res.returncode == 0, res.stdout + res.stderr
    assert "Options(seeders=(TagSeeder,))" in res.stdout
    assert (app / "factories" / "tag_factory.py").is_file()
    assert (app / "seeders" / "tag_seeder.py").is_file()
    assert "CREATE_TAGS" in (app / "migrations" / "__init__.py").read_text(encoding="utf-8")
    assert not (app / "database").exists()
    assert cli(target, "migrate").returncode == 0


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


def test_generators_write_the_tables_that_their_classes_need(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    # A mention in a docstring is not a migration.
    (target / "app/actions/notes.py").write_text(
        '''"""Add workflows_migration() one day."""\n''', encoding="utf-8"
    )
    elsewhere = cli(target, "make:workflow", "Elsewhere", "--dir=app/flows")
    assert "workflows_migration()" in " ".join(elsewhere.stdout.split())
    for step in (
        ("make:notification", "PostIsOnline"),
        ("make:notification", "PostIsOffline"),
        ("make:workflow", "ReviewPost"),
        ("make:workflow", "ArchivePost"),
    ):
        done = cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr
    migrations = target / "app/database/migrations"
    assert len(list(migrations.glob("*_create_notifications_table.py"))) == 1
    assert len(list(migrations.glob("*_create_workflow_tables.py"))) == 1
    migrate = cli(target, "migrate")
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    assert "create_workflow_tables" in migrate.stdout


def test_a_json_handler_has_the_actions_that_are_asked_for(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    done = cli(target, "make:handler", "ApiPosts", "--actions=destroy,index,store,show,update")
    assert done.returncode == 0, done.stdout + done.stderr
    said = "".join(done.stdout.split())
    assert 'router.delete("/posts/{post}",api_posts.destroy)' in said

    routes = "".join(
        f'    router.{verb}("{path}", api_posts.{action}).name("api.posts.{action}")\n'
        for verb, path, action in (
            ("get", "/posts", "index"),
            ("post", "/posts", "store"),
            ("get", "/posts/{post}", "show"),
            ("put", "/posts/{post}", "update"),
            ("delete", "/posts/{post}", "destroy"),
        )
    )
    api = target / "app/routes/api.py"
    text = api.read_text(encoding="utf-8").replace("import ping", "import api_posts, ping")
    api.write_text(text + routes, encoding="utf-8")
    (target / "tests/feature/test_api_posts.py").write_text(
        """from karu.testing import TestClient


async def test_posts_can_be_listed(client: TestClient) -> None:
    (await client.get("/api/posts")).assert_ok()
""",
        encoding="utf-8",
    )
    assert_checks_pass(target)

    wrong = cli(target, "make:handler", "ApiTags", "--actions=publish")
    assert wrong.returncode == 1 and "publish" in wrong.stdout + wrong.stderr


def test_make_agent_writes_an_agent_that_the_app_can_load(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    done = cli(target, "make:agent", "Support")
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'name="support"' in (target / "app/agents/support.py").read_text(encoding="utf-8")
    assert "Options(ai_model=...)" in done.stdout
    assert cli(target, "make:agent", "Sales").returncode == 0
    assert "AI_MODEL=" not in (target / ".env.example").read_text(encoding="utf-8")
    assert_checks_pass(target)


def test_a_policy_uses_the_right_article(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path)
    assert cli(target, "make:model", "Appointment").returncode == 0
    assert cli(target, "make:policy", "Appointment").returncode == 0
    policy = (target / "app/models/appointment_policy.py").read_text(encoding="utf-8")
    assert "with an appointment." in policy


def test_an_id_column_points_to_the_model_of_that_name(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for step in (
        ("make:model", "User", "-m"),
        ("make:model", "TicketType", "-m", "-f"),
        ("make:migration", "add_user_id_and_shop_id_to_ticket_types"),
        ("make:model", "Order", "-m", "-f", "ticket_type_id", "shop_id"),
        ("make:model", "Device", "-m", "-f", "device_id"),
    ):
        done = cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr
    migrations = target / "app" / "database" / "migrations"
    added = next(migrations.glob("*_add_user_id_and_shop_id_*.py")).read_text(encoding="utf-8")
    assert 't.foreign_id("user_id").nullable().index().constrained("users"' in added
    assert 't.string("shop_id", 255).nullable()' in added
    order = (target / "app" / "models" / "order.py").read_text(encoding="utf-8")
    assert 'ForeignKey("ticket_types.id")' in order
    assert "ticket_type: Mapped[TicketType]" in order
    assert "shop_id: Mapped[str]" in order
    # A required key to its own table would leave no way to save the first row.
    device = (target / "app" / "models" / "device.py").read_text(encoding="utf-8")
    assert "ForeignKey" not in device
    # A ticket type's name is no person's.
    factory = target / "app" / "database" / "factories" / "ticket_type_factory.py"
    assert "fake.name()" not in factory.read_text(encoding="utf-8")
    assert_checks_pass(target)
    assert cli(target, "migrate").returncode == 0


@pytest.mark.parametrize("api", [True, False])
def test_make_test_requests_the_handler_s_route(tmp_path: Path, api: bool) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=api, ssr=not api)
    name = "ApiBooks" if api else "Books"
    assert cli(target, "make:handler", name).returncode == 0
    early = cli(target, "make:test", "Books")
    assert "The books handler has no GET route" in early.stdout + early.stderr
    (target / "tests" / "feature" / "test_books.py").unlink()

    routes = target / "app" / "routes" / ("api.py" if api else "web.py")
    module = "api_books" if api else "books"
    text = routes.read_text(encoding="utf-8").replace(
        "from karu.routing import Router\n",
        f"from karu.routing import Router\n\nfrom app.handlers import {module}\n",
    )
    # At the top of register(), so that no guard of a group covers it.
    text = text.replace(
        "    del cfg\n", f'    del cfg\n    router.get("/books", {module}.index)\n', 1
    )
    routes.write_text(text, encoding="utf-8")
    done = cli(target, "make:test", "Books")
    assert done.returncode == 0, done.stdout + done.stderr
    test = (target / "tests" / "feature" / "test_books.py").read_text(encoding="utf-8")
    assert f'client.get("{"/api" if api else ""}/books")' in test
    tested = run([sys.executable, "-m", "pytest", "-q", "tests/feature/test_books.py"], target)
    assert tested.returncode == 0, tested.stdout + tested.stderr

    # A guarded route would answer a plain request with 401.
    open_route = f'    router.get("/books", {module}.index)\n'
    guard = "router.middleware(lambda request, call_next: call_next(request))."
    guarded = open_route.replace("router.", guard)
    routes.write_text(routes.read_text(encoding="utf-8").replace(open_route, guarded), "utf-8")
    (target / "tests" / "feature" / "test_books.py").unlink()
    assert cli(target, "make:test", "Books").returncode == 0
    test = (target / "tests" / "feature" / "test_books.py").read_text(encoding="utf-8")
    assert 'client.get("/up")' in test


def test_an_enum_field_writes_its_class(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    fields = ("status:enum:draft,paid", "kind:enum:small,extra_large?")
    done = cli(target, "make:model", "Order", "-m", "-f", *fields)
    assert done.returncode == 0, done.stdout + done.stderr
    model = (target / "app" / "models" / "order.py").read_text(encoding="utf-8")
    assert 'class OrderStatus(StrEnum):\n    """What ``status`` can be."""' in model
    assert '    EXTRA_LARGE = "extra_large"\n' in model
    assert "kind: Mapped[OrderKind | None]" in model
    (target / "tests" / "feature" / "test_orders.py").write_text(_SAVES_AN_ORDER, "utf-8")
    assert_checks_pass(target)
    long = ("delivery_channel:enum:email,sms", "escalation_level:enum:tell_the_whole_team_at_once")
    done = cli(target, "make:model", "SubscriptionInvoiceReminder", "-f", *long)
    assert done.returncode == 0, done.stdout + done.stderr
    assert_checks_pass(target)
    assert cli(target, "make:model", "Other", "a1:enum:x", "a_1:enum:y").returncode == 1
    for wrong in ("state:enum", "state:enum:a,a", "state:enum:1st", "state:string:a,b"):
        assert cli(target, "make:model", "Other", wrong).returncode == 1, wrong


_SAVES_AN_ORDER = """from __future__ import annotations

from karu.testing import TestClient

from app.database.factories.order_factory import OrderFactory
from app.models.order import OrderStatus


async def test_an_order_is_saved(client: TestClient) -> None:
    async with client.refresh_database():
        order = await OrderFactory().create()
        assert order.status is OrderStatus.DRAFT
"""


def test_a_migration_named_after_a_table_of_karu_makes_it(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    for name in ("create_queue_tables", "create_notifications_table", "create_sessions_table"):
        made = cli(target, "make:migration", name)
        assert made.returncode == 0, made.stdout + made.stderr
    migrations = target / "app" / "database" / "migrations"
    (queue,) = migrations.glob("*_create_queue_tables.py")
    assert "await create_queue_tables(schema)" in queue.read_text(encoding="utf-8")
    migrated = cli(target, "migrate")
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr

    again = cli(target, "make:migration", "create_queue_tables")
    assert again.returncode == 1
    assert "already" in again.stdout + again.stderr
    own = cli(target, "make:migration", "create_cache_tables", "key:string")
    assert own.returncode == 0, own.stdout + own.stderr
    (cache,) = migrations.glob("*_create_cache_tables.py")
    assert "karu.cache" not in cache.read_text(encoding="utf-8")


def test_a_test_for_a_guarded_route_signs_in(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    made = cli(target, "make:handler", "ApiWidgets")
    assert made.returncode == 0, made.stdout + made.stderr
    routes = target / "app" / "routes" / "api.py"
    text = routes.read_text(encoding="utf-8").replace(
        "from app.handlers import current_tokens, ping",
        "from app.handlers import api_widgets, current_tokens, ping",
    )
    routes.write_text(
        text.rstrip() + '\n    router.get("/widgets", api_widgets.index)\n', encoding="utf-8"
    )
    handler = target / "app" / "handlers" / "api_widgets.py"
    source = handler.read_text(encoding="utf-8")
    assert "async def index(" in source
    # A page that reads the database, which the test has to set up.
    handler.write_text(
        source.replace(
            "from karu.web import",
            "from karu import require_app\nfrom karu.web import",
        ).replace(
            "    del request\n",
            '    del request\n    await require_app().db.table("api_tokens").count()\n',
        ),
        encoding="utf-8",
    )
    test = cli(target, "make:test", "ApiWidgets")
    assert test.returncode == 0, test.stdout + test.stderr
    written = (target / "tests" / "feature" / "test_api_widgets.py").read_text(encoding="utf-8")
    assert 'client.get("/api/widgets")).assert_unauthorized()' in written
    assert "acting_as(ApiToken(" in written
    assert_checks_pass(target)


def test_a_test_for_a_members_page_creates_the_user(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=True, auth=True)
    made = cli(target, "make:handler", "Reports")
    assert made.returncode == 0, made.stdout + made.stderr
    routes = target / "app" / "routes" / "web.py"
    text = routes.read_text(encoding="utf-8")
    assert "def _member_routes(" in text
    text = text.replace("from app.handlers import ", "from app.handlers import reports, ", 1)
    head, _, tail = text.partition("def _member_routes(router: Router) -> None:\n")
    docstring, newline, rest = tail.partition("\n")
    routes.write_text(
        f"{head}def _member_routes(router: Router) -> None:\n{docstring}{newline}"
        f'    router.get("/reports", reports.index)\n{rest}',
        encoding="utf-8",
    )
    test = cli(target, "make:test", "Reports")
    assert test.returncode == 0, test.stdout + test.stderr
    written = (target / "tests" / "feature" / "test_reports.py").read_text(encoding="utf-8")
    assert "UserFactory().create()" in written
    checked = run([sys.executable, "-m", "pytest", "-q", "tests/feature/test_reports.py"], target)
    assert checked.returncode == 0, checked.stdout[-3000:]


def test_factory_values_and_types_follow_the_field_s_name(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    made = cli(target, "make:model", "Patient", "-f", "-m", "national_id", "dob", "currency")
    assert made.returncode == 0, made.stdout + made.stderr
    model = (target / "app" / "models" / "patient.py").read_text(encoding="utf-8")
    assert "national_id: Mapped[str]" in model and "dob: Mapped[date]" in model
    factory = target / "app" / "database" / "factories" / "patient_factory.py"
    values = factory.read_text(encoding="utf-8")
    assert '"national_id": fake.numerify("########")' in values
    assert '"dob": fake.date_of_birth()' in values
    assert '"currency": fake.currency_code()' in values
    refused = cli(target, "make:model", "Tag", "name:string:unique")
    assert refused.returncode == 1
    assert "in the migration" in refused.stdout + refused.stderr
    assert_checks_pass(target)


def test_a_seeder_and_a_team_model_s_policy_say_the_right_things(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=True, auth=True, teams=True)
    for step in (
        ("make:model", "ClassSession", "-m", "--team"),
        ("make:seeder", "ClassSession"),
        ("make:policy", "ClassSession"),
    ):
        done = cli(target, *step)
        assert done.returncode == 0, done.stdout + done.stderr
    seeder = target / "app" / "database" / "seeders" / "class_session_seeder.py"
    assert 'ClassSessionSeeder = seeder("class_session"' in seeder.read_text(encoding="utf-8")
    policy = (target / "app" / "models" / "class_session_policy.py").read_text(encoding="utf-8")
    assert 'team_can("class_session.update")' in policy
    assert "user_id" not in policy
    checked = run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], target)
    assert checked.returncode == 0, checked.stdout


def test_middleware_after_a_sign_in_counts_too() -> None:
    token = via(api_token)
    assert sign_in_of([token, RequireTokenScopes("a:read"), Throttle(1, 1)]) == "token"
    assert sign_in_of([token, RequireVerifiedEmail()]) == "other"
    assert sign_in_of([token, object()]) == "unknown"
    assert sign_in_of([Authenticate(), RequireVerifiedEmail()]) == "user"


def test_make_model_sorts_imports_and_supports_json_encrypted_decimal(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, api=True)
    assert cli(target, "make:model", "ApiClient", "name").returncode == 0
    done = cli(
        target,
        "make:model",
        "Webhook",
        "api_client:ApiClient",
        "amount:decimal",
        "payload:json",
        "signing_secret:encrypted",
        "published_at:datetime?",
        "-m",
        "-f",
    )
    assert done.returncode == 0, done.stdout + done.stderr

    model = (target / "app" / "models" / "webhook.py").read_text(encoding="utf-8")
    assert (
        "from app.models.api_client import ApiClient\nfrom app.models.base import Base\n" in model
    )
    assert "amount: Mapped[Decimal] = mapped_column(orm.Numeric(10, 2))" in model
    assert "payload: Mapped[dict[str, Any]] = mapped_column(orm.Json)" in model
    assert (
        "signing_secret: Mapped[Encrypted[str]] = mapped_column(orm.EncryptedText(Encrypted))"
        in model
    )
    assert "published_at: Mapped[datetime | None] = mapped_column(default=None)" in model

    migrations = sorted((target / "app" / "database" / "migrations").glob("*_create_webhooks.py"))
    assert len(migrations) == 1
    migration = migrations[0].read_text(encoding="utf-8")
    assert 't.decimal("amount", 10, 2)' in migration
    assert 't.json("payload")' in migration
    assert 't.text("signing_secret")' in migration
    assert 't.timestamp_tz("published_at").nullable()' in migration

    factory = (target / "app" / "database" / "factories" / "webhook_factory.py").read_text(
        encoding="utf-8"
    )
    assert '"amount": Decimal("9.99")' in factory
    assert '"payload": {}' in factory
    assert '"signing_secret": Encrypted(fake.password())' in factory

    seeder = cli(target, "make:seeder", "WorkspaceProjectSeeder")
    assert seeder.returncode == 0, seeder.stdout + seeder.stderr
    seeder_text = (
        target / "app" / "database" / "seeders" / "workspace_project_seeder.py"
    ).read_text(encoding="utf-8")
    assert all(len(line) <= 100 for line in seeder_text.splitlines())

    assert_checks_pass(target)


def test_make_handler_auth_wraps_pages_in_app_shell(tmp_path: Path) -> None:
    ssr_auth = scaffold_app("ssr-auth", dest_dir=tmp_path, jinja=True, auth=True)
    done_ssr = cli(ssr_auth, "make:handler", "Reports", "--auth")
    assert done_ssr.returncode == 0, done_ssr.stdout + done_ssr.stderr
    assert "inside the auth group in app/routes/web.py" in done_ssr.stdout
    ssr_view = (ssr_auth / "resources/views/pages/reports/index.html").read_text(encoding="utf-8")
    assert '{% extends "layouts/app.html" %}' in ssr_view
    assert '{% set here = "reports.index" %}' in ssr_view

    done_public = cli(ssr_auth, "make:handler", "About")
    assert done_public.returncode == 0, done_public.stdout + done_public.stderr
    public_view = (ssr_auth / "resources/views/pages/about/index.html").read_text(encoding="utf-8")
    assert '{% extends "layouts/base.html" %}' in public_view

    react_auth = scaffold_app("react-auth", dest_dir=tmp_path, auth=True)
    done_react = cli(react_auth, "make:handler", "Reports", "--auth")
    assert done_react.returncode == 0, done_react.stdout + done_react.stderr
    react_page = (react_auth / "resources/js/pages/Reports/Index.tsx").read_text(encoding="utf-8")
    assert 'import { AppShell } from "../../components/AppShell";' in react_page
    assert '<AppShell title={_("Reports")}>' in react_page

    # Refuses --auth on JSON/Api* handlers and apps without an auth shell.
    refused_api = cli(react_auth, "make:handler", "ApiReports", "--auth")
    assert refused_api.returncode == 1
    assert "--auth applies to page handlers" in refused_api.stdout + refused_api.stderr

    plain_ssr = scaffold_app("plain-ssr", dest_dir=tmp_path, jinja=True)
    refused_plain = cli(plain_ssr, "make:handler", "Reports", "--auth")
    assert refused_plain.returncode == 1
    assert "layouts/app.html" in refused_plain.stdout + refused_plain.stderr
