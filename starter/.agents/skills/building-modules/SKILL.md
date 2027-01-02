---
name: building-modules
description: The standard shape of every model, migration, handler, policy, job, event, notification, command, page and test in a Karu app. Use before adding or changing any feature, and when tests/test_standards.py fails.
---

# Building Modules

A **module** is everything one resource needs, spread over the standard folders under one noun: `Post`, `post_policy.py`, `posts.py`, `Posts/Index.tsx`, `test_posts.py`. `tests/test_standards.py` checks the shape below against the running app, so a file in the wrong place, or one that nothing uses, fails the tests.

[examples.md](examples.md) has one complete module, with every kind of file. Copy its style. For an API that is not in it, read the bundled guides: `uv run python -c "from karu.docs import docs_dir; print(docs_dir())"` (`karu.docs`).

## Steps

1. Generate the files: `uv run python main.py make:<kind> <Name>`. It picks the folder and the name, and lists the class where the app looks for it. `python main.py list` shows every generator.
2. Fill them in, in this order: migration, model, factory, policy, handler, routes, page, tests, then events, jobs and the rest.
3. Run `uv run ruff check . && uv run ruff format . && uv run ty check && uv run pytest`, and `pnpm run types:check` when the app has a frontend. All must pass.

## Where things go

| Kind | File | Defines | Listed in |
| --- | --- | --- | --- |
| Roles, with `karu-contrib[teams]` | `app/roles.py` | named constants and `Role(...)` tuples | `TeamsPackage(...)` in `app/bootstrap.py` |
| Own theme | `app/theme.py` | `THEME = ThemeTokens(...)` | `brand=` in `app/bootstrap.py` |
| Model | `app/models/post.py` | `class Post(orm.Timestamps, Base)` | `__all__` of `app/models/__init__.py` |
| Policy | `app/models/post_policy.py` | `class PostPolicy` with `auth.Ability` attributes | |
| Migration | `app/database/migrations/m<time>_create_posts.py` | `MIGRATION`, named like the file | `MIGRATIONS`, oldest first |
| Factory | `app/database/factories/post_factory.py` | `class PostFactory(Factory[Post])` | |
| Seeder | `app/database/seeders/post_seeder.py` | `PostSeeder = seeder("posts", ...)` | `SEEDERS` |
| Handler | `app/handlers/posts.py`, JSON in `api_posts.py` | `async def index(request: Request) -> Response`, ... | `router.resource(...)` in `app/routes/` |
| Form | the handler's file | `class PostForm(BaseModel)` | |
| Action, or your own `via()` resolver | `app/actions/publish_post.py` | `async def publish_post(...)`, and the types that only it returns | |
| Event | `app/events/post_published.py` | frozen dataclass `PostPublished` | |
| Listener | `app/listeners/queue_post_mail.py` | `async def` or `def` `queue_post_mail(event: PostPublished) -> None` | `LISTENERS`, with its event |
| Job | `app/jobs/mail_author.py` | `@job @dataclass(slots=True) class MailAuthor` | `JOBS` |
| Notification | `app/notifications/post_is_online.py` | `class PostIsOnline(Notification)` | |
| Mail | `app/mails/weekly_digest.py` | frozen dataclass `WeeklyDigest` with `build` | |
| Command | `app/commands/publish_drafts.py` | `class PublishDrafts`, named `posts:publish-drafts` | `COMMANDS` |
| Workflow | `app/workflows/import_posts.py` | `class ImportPosts(Workflow)` | `WORKFLOWS` |
| Agent | `app/agents/assistant.py` | `assistant = Agent(...)` | |
| Page builder block | `app/blocks/testimonial.py` | `Testimonial = Component(...)` | the `components` of the builder |
| Feature flag, validation rule | `app/features/`, `app/rules/` | named like the file | |
| Page | `resources/js/pages/Posts/Index.tsx` | default export; `"Posts/Index"` in the handler | |
| Template | `resources/views/pages/posts/index.html` | `"pages/posts/index"` in the handler | |
| Test | `tests/feature/test_posts.py` | one file, or more, for each handler file | |

There is no `utils`, `helpers`, `common` or `policies` folder. Shared clients, typed settings, `Setting(...)` definitions, and `MLPackage` specs go in `app/services.py`, and steps that more than one caller needs go in `app/actions/`.

## Rules

**Every file**
- One public thing per file, and the file has its name in snake_case.
- Type every function. Read the time with `karu.dates.now()`, and settings in `Services.build`.
- Wrap text that a person reads in `gettext` (`_`), in Python, in pages and in templates.

**Models and data**
- Put `init=False` on keys that the database makes and on relations. Mark secret columns `info=orm.HIDDEN`.
- The migration decides the table: name lengths, foreign keys with `on_delete`, and an index on each column you filter or sort by. Never change a migration that has run; add another.
- A factory makes a valid row by itself, except for the foreign keys, which the caller passes.

**Handlers**
- Only `index`, `create`, `store`, `show`, `edit`, `update` and `destroy` are public. Anything else is an action of another resource: publishing is `published_posts.store`, not `posts.publish`.
- Four steps, in this order: load, authorize, validate, act. Then respond.
- Show a visitor only what they may read: start a public list or page from a query such as `Post.published()`, and answer 404 for the rest.
- Change data only for a user a policy allows, with `await auth.authorize(PostPolicy.update, post)`. `auth.require_user(User)` returns the signed-in user, or answers 401.
- When two requests may change one row (stock, a balance, a seat), put the condition into the write or lock the row, as the database guide shows.
- Give a page or an API a response model such as `PostItem`, not the database model, which sends every column that is not hidden.
- Redirect with status 303 after a form, and answer an API with `created(...)` or `no_content()`.

**Work outside the request**
- Slow work and other services belong in a job. A job, an event and a workflow carry ids, never models.
- A job may run twice, so check whether the work is already done.
- Dispatch events and jobs after the database block, so that they see the saved row.

**Authentication**
- Declare the user provider once on `Options(users=ModelUsers(User, remember_token_col="remember_token_hash"))`, shared by `Authenticate()`, `request.app.session_guard`, WebSockets, `karu-contrib[admin]`, `karu-contrib[pages]`, and `karu-contrib[teams]`.
- Model auth endpoints as resource handlers (`registrations`, `sessions`, `email_verifications`, `password_resets`), never custom verbs like `login` or `register`.
- Lowercase emails in forms (`StringConstraints(to_lower=True)`) and models, verify credentials via `attempt_throttled()`, throttle every auth route, queue verification/reset mails (`queue=True`), and call `karu.broadcast.disconnect_user(user)` after manual session or password changes. Follow `authentication.md` in `karu.docs`.

**Monitoring & operations**
- Keep `Routes(health="/up", ready="/ready")` configured for orchestrator liveness and readiness checks.
- Log structured fields through `karu.log` with `Options(log_secret_keys=...)` for app-specific secrets, compose error trackers via `Options(errors=Errors(report=...))`, enable `/metrics` with `METRICS_AUTH_TOKEN`, and set `TracingConfig(ignore_incoming_headers=True)` when using `karu[otel]` behind public traffic.
- For operational health, configure `karu-contrib[admin]` (`AdminPackage(can_operate=...)`) and schedule `admin:check --mail=...`, `admin:prune-history --days=365`, `workflow:recover`, `workflow:prune`, and `ai:prune`. See `deployment-and-observability.md`.

**Live updates**
- Start the name of each channel with `private-` or `presence-` unless everyone may read it, and register who may join in `app/routes/channels.py`.

**Tests**
- For each handler test what it does, who may not do it, and what it refuses.
- Make rows with factories inside `client.refresh_database()`, and use the fakes as `with client.fake_queue() as queue:`.

## When the check fails

Each line names a file and what to do. Fix the file. Only when the app has a good reason to differ, add the path to `exempt` in `tests/test_standards.py` with a comment that says why. The check also reports an exemption that is no longer needed.
