---
name: building-packages
description: The standard shape of a reusable Karu package (karu-<name>) with its own routes, tables, commands, settings, translations and tests. Use when a feature should work in more than one app.
---

# Building Packages

A package is a normal Python distribution with one class that registers everything it brings. Build one only when a second app needs the feature. Until then it is a [module](../building-modules/SKILL.md) of the app.

`contract_package`, run by the package's own test, checks the rules marked with ✓. [example.md](example.md) is one complete package. For what a package can register, read "Modular Packages" in `structure-and-config.md`: `uv run python -c "from karu.docs import docs_dir; print(docs_dir())"` (`karu.docs`).

## Layout

Start with `uv run python main.py make:package announcements`. It writes the folder beside the app with a class that registers nothing yet, and its check. Then add the files you need:

```text
karu-announcements/
  pyproject.toml            # distribution karu-announcements
  CHANGELOG.md              # what changed in each version
  README.md                 # what it does, how to add it, its settings, options, commands and routes
  src/karu_announcements/
    __init__.py             # exports AnnouncementsPackage and what apps may import
    py.typed                # empty, tells type checkers to read the types
    package.py              # AnnouncementsPackage
    settings.py             # Settings, which register() makes and handlers read
    models.py               # its own Base, and its models
    migrations.py           # MIGRATIONS, oldest first
    handlers.py, routes.py  # only if it has routes
    commands.py             # only if it has commands
    locales/, views/        # only if it has text or templates
  tests/
    test_package.py         # contract_package, and the behavior in a small app
```

## Rules

**The class**
- ✓ `AnnouncementsPackage` is a `dataclass(frozen=True, slots=True)` with a method `register(self, r: Registrar) -> None`. An app writes `Options(packages=(AnnouncementsPackage(),))` and nothing else.
- ✓ Options are its fields. Give each one a default that is safe, so that the package works without any.
- `register` only registers. Open connections and start work in `r.on_startup`, and close them in `r.on_shutdown`.
- No global state: two apps in one process may use the package with different options. Handlers read shared objects with `karu.services_of(...)`.

**Names, so that two packages never clash**
- ✓ Settings start with the package's name, `ANNOUNCEMENTS_LIMIT`, and are read with `r.env` in `register`. A wrong value stops the app at startup.
- ✓ So do commands (`announcements:publish`), route names (`announcements.index`), tables (`announcements`, `announcements_reads`), features, rate limiters, view namespaces and channels (`private-announcements.{id}`).
- ✓ Migrations are named `announcements_0001_create_announcements` and are numbered. Never change one that was released.

**The app's data & auth**
- ✓ No foreign key to a table of the app. A package's migrations run first, so keep a user's id in an indexed `user_id` column.
- Never import from `app`. Take what the package needs from the app as an option, such as a function that says who may publish.
- Routes that change data, or that show what is private, ask such an option, and allow nobody when it is missing. Put `Authenticate` before your access middleware on every protected route, and if the package needs `Options(users=...)`, fail fast in `r.on_startup(...)` when `users` is unset. Sign out with `logout_current_device()`.
- Keep handler modules to standard resource verbs (`index`, `create`, `store`, `show`, `edit`, `update`, `destroy`), as in `building-modules`.

**Extensibility, errors & the rest**
- Let other packages extend yours cleanly with `karu.builder(r, ...)` (order-independent, conflict-safe at boot).
- `r.errors(Errors(report=..., render=...))` composes across packages and the app: every `report` hook runs isolated, and `render` hooks run app-first then packages in registration order until one returns a `Response`.
- Put text that a person reads through `gettext`, ship `locales/`, and add it with `r.translations(...)`. An app can translate it again.
- If the package ships a UI (`views/` or CSS/JS assets), build it mobile-first (phone-first base CSS scaled up with `min-width` breakpoints, `<meta name="viewport">`, zero horizontal overflow at `390×844` and `320×640`, `>= 44px` primary touch targets, responsive tables/toolbars) and cover it with mobile-viewport Playwright E2E tests (and `r.verify_scenarios(...)` where applicable).
- Need `karu>=` the version you test with, and nothing else unless the package can't work without it. Guard optional extras (such as `croniter` for `schedule`) before registering optional hooks.
- Say what changed in a `CHANGELOG.md`, with a new major version for a changed option, setting, table or route name.

## Working on it

Add it to an app from a folder with `uv add --editable ../karu-announcements`, list it in `Options(packages=...)`, and run `uv run python main.py migrate`. In the package run `uv run ruff check . && uv run ruff format . && uv run ty check && uv run pytest`.
