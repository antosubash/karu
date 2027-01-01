# Karu Principles

Karu is a learning experiment: how far can the design of the framework that inspired it be carried into Python, and how good can the result be? That framework, linked in the [README](../README.md) and called "the reference" here, is the model for how Karu is organized and how it should feel to use. Karu carries over the design, not every feature: the [scope](architecture.md#scope) says what is in and what is out. This document records the principles Karu takes from it, how each one reads in Python, and where Karu deliberately differs.

Use it to settle design questions. `AGENTS.md` holds the binding engineering rules, and [`architecture.md`](architecture.md) holds the scope, hybrid stack, security invariants, and dialect capability matrix.

Reference baseline: `v0.5.0` (2026-12-22). The implementation plan was written against `v0.4.0`.

## How to use the reference

1. Before designing or changing a feature, read the matching guide in the reference's bundled docs and its Go source. Do not work from memory of its PHP counterpart.
2. Keep the concept, the vocabulary, the defaults, and the failure behavior. Translate the syntax into idiomatic Python.
3. Where Python calls for something different, choose the Python way and record it under [Deliberate differences](#deliberate-differences).

## Framework principles

1. **Productive from day one.** The framework is full-stack and complete. Routing, validation, data, queues, mail, realtime, and the frontend work together without assembling parts.
2. **No global state.** The application travels in the scope of each request, job, command, and scheduled task. Any number of apps can run side by side, so tests can run in parallel.
3. **Explicit wiring in one place.** The bootstrap module lists everything the app runs. Karu never scans directories to discover code. `main.py` and the tests build the app from the same options.
4. **Report every startup problem at once.** Invalid settings, conflicting routes, and unregistered parts stop the app before it accepts a request, in one combined error.
5. **A predictable startup order.** Configuration, then packages, then the application, then checks, then services. The application comes after packages, so it always has the last word.
6. **One extension mechanism.** A package has a `register` method and can add anything an app can add.
7. **Shared services are built once.** The app's own clients are constructed at startup from typed settings, and dependencies are passed explicitly. Services hold no per-request state.
8. **Direct, concrete code.** Prefer direct model queries, concrete types, and visible control flow. Add an interface only when there is a second implementation or a test needs a fake.
9. **Testing is part of the feature.** Most tests send a request through the real middleware, routing, and handlers. Every subsystem has a fake, and the clock is controllable.
10. **Secure defaults.** Validation is not authorization, and authentication is not authorization. Proxies are untrusted until configured, and raw SQL is always parameterized.
11. **Documentation ships with the code.** Guides are bundled and match the installed version, so people and coding agents read the right API instead of guessing.

12. **Rely on what is already well built.** Karu is built to last and to be easy to maintain, so it owns only what makes it Karu. Use everything already available in installed packages — including pure-ASGI Starlette middleware and utilities — instead of reimplementing it. See [Own code or a package](#own-code-or-a-package).
13. **Starts on one node, scales cleanly across many.** Every feature works locally on one machine with SQLite or PostgreSQL and zero external services, and scales horizontally across multiple nodes with PostgreSQL, Redis, and S3-compatible object storage without rewriting app code.

## Own code or a package

Own what makes Karu Karu: the app, its scope, routing, wiring, and how the parts fit together. For everything else, look for help in this order:

1. The Python standard library.
2. A package Karu already installs, used as fully as possible (including Starlette's pure-ASGI middleware such as `GZipMiddleware`, `HTTPSRedirectMiddleware`, and utilities, avoiding only `BaseHTTPMiddleware` because it breaks streaming and context propagation).
3. A new package, if it passes every check below.
4. Our own code, only when no installed package fits or when Karu must enforce a security or fail-fast invariant that the package does not provide (keeping any wrapper as thin as possible).

A new package must:

- solve a problem that is hard to get right, such as security, a protocol or a file format, or replace a large part of our code;
- be widely used, released in the last 12 months, and backed by more than one person or an organization;
- work with async code, every Python version Karu supports, and Karu's no-globals rule;
- have a permissive license and bring few packages of its own;
- go in an optional extra unless every app needs it.

Let apps use the package's own API. Do not wrap it only to rename it. Record each new package and the reason below.

| Package | Where | Why |
| --- | --- | --- |
| `httpx2` | Core, in place of `httpx` | The maintained successor of `httpx`, from the Pydantic team, with the same API |
| `authlib` | Extra `karu[social]` | The OAuth and OpenID Connect protocol for social login. It replaces our own login exchange, and it checks id_tokens, which we could not do |
| `joserfc` | Extras `karu[social]` and `karu[push]` | Authlib's own package for signed tokens. Karu calls it directly to check their signatures, and to sign the tokens that push services ask for |
| `http-ece` | Extra `karu[push]` | The encryption of push messages (RFC 8188 and 8291), by the author of the RFCs. It needs only `cryptography`. `pywebpush`, which builds on it, brings `aiohttp` and `requests`, and Karu has an HTTP client |
| `standardwebhooks` | Extra `karu[webhooks]` | Signing and checking webhooks as [Standard Webhooks](https://www.standardwebhooks.com/) describes, which receivers can check with any such library. It brings no packages of its own. Apps call it directly, so Karu has no code for it |

## Core vs. Contrib

Karu is split across two repositories with a strict boundary: **`karu` is the framework; `karu-contrib` holds everything feature-specific or domain-specific.**

### What belongs in `karu` (core framework)

- **The spine:** `App`, `Options`, `Package`, `Registrar`, `UnitScope`, fail-fast startup validation, CLI, and `karu.testing` fakes and contracts.
- **Foundational web and infrastructure primitives:** HTTP/ASGI/WebSockets, routing, middleware, sessions, auth, validation, views, Inertia, i18n, DB/ORM/migrations, cache, queues, schedule, storage, mail, broadcast, search, workflows, feature flags, runtime settings, audit trail, PWA, metrics/OTel, `karu[ai]`, and `karu.verify`.
- **General-purpose extension hooks:** lifecycle events (`CacheEvent`, `MailSent`, `HttpRequestFinished`, etc.), `Registrar.readiness_check()`, and `contract_package()`.
- **Framework repo fixtures and scaffolding:** `starter/`, `karu new` templates and `make:*` generators (which may wire optional flags to `karu-contrib[...]`), core benchmarks, and bundled framework docs.

Core never ships opinionated domain UIs or domain-specific tables (such as admin panels, CMS collections, page builders, team management, or activity inspector UIs), and never imports `karu_contrib` at runtime.

### What belongs in `karu-contrib` (feature- and domain-specific modules)

- Everything **feature-specific or domain-specific** shipped as an opt-in `Package` (`admin`, `content`, `ml`, `monitor`, `pages`, `teams`, and future vertical modules).
- Anything that ships its own **opinionated UI pages, routes, templates, CSS, or domain tables**, or can be added/removed via `Options(packages=(...,))` and a `karu-contrib[<extra>]` dependency.
- Every contrib module uses **only `karu`'s public API** (never `karu._*`), lives isolated under `src/karu_contrib/<module>/`, is never eagerly imported by `karu_contrib/__init__.py`, passes `contract_package()`, and depends on a compatible `karu>=X.Y.Z` range.

### When something is missing in the framework

If building a contrib module or an app reveals a missing capability in `karu`, **do not** work around it with private `karu._*` imports or duplicate framework plumbing inside `karu-contrib`. Instead, open a **Framework Feature / Hook Request** issue on `antosubash/karu` explaining:

1. What is missing in the framework;
2. Why it belongs in `karu` core rather than `karu-contrib` or app code (for example, it needs `UnitScope`, ASGI, or ORM lifecycle access, or is a general-purpose hook/primitive needed across apps and packages);
3. The proposed public API or hook shape.

Add the general-purpose primitive or hook to `karu` first, then build the feature- or domain-specific module on top of it in `karu-contrib`.

### What belongs in neither repository

- **Product-specific business logic or custom UIs** belong in the application (`app/`).
- **Outside SaaS or vendor integrations** stay out of both repositories (see [Scope](architecture.md#scope)); apps or third-party packages integrate them directly using Karu's primitives.

## Application conventions

- **Resource handlers.** One module per resource, with `index`, `create`, `store`, `show`, `edit`, `update`, and `destroy`. When an operation does not fit, add a sub-resource, not a new verb: publishing a post is `published_posts.store`.
- **Thin handlers.** Read and validate input, authorize, act, return a response.
- **Actions are plain functions.** Put a multi-step operation that is reused, or that would crowd a handler, in `actions/`. Do not wrap it in a class.
- **Thin scheduled work.** Schedule entries point at a job or function that can be tested on its own.
- **Request-independent code.** Only handlers and middleware take a `Request`. Pass values onward so the same function works from a job, a command, or a test.
- **Names carry meaning.** Domain nouns for types, verbs for operations, and `is_`, `has_`, `can_`, or `should_` for predicates. No `utils`, `helpers`, or `common` modules.
- **Code reads top-down.** High-level operations come first, then the helpers they call. Comments explain a non-obvious why.
- **Follow the neighbors.** Match existing patterns before adding a second way to do the same thing.
- **Organize by domain.** Middleware lives with its feature, and a model's policy lives with the model.
- **Authentication standard.** Declare the user provider once on `Options(users=ModelUsers(User, ...))` so web auth, WebSockets, and `karu-contrib` modules (`admin`, `pages`) share it. Build auth with resource handlers (`registrations`, `sessions`, `email_verifications`, `password_resets`), lowercase emails in forms and models, verify logins with `attempt_throttled()`, throttle every auth endpoint, queue verification and reset mails, and call `broadcast.disconnect_user(user)` after manual session or password changes. `karu new --auth` writes this code, and `authentication.md` explains it.
- **Monitoring standard.** Expose `/up` (liveness) and opt-in `/ready` (readiness), emit structured logs through `karu.log` with `Options(log_secret_keys=...)`, compose error reporters with `Errors(report=...)`, opt into `/metrics` (with `METRICS_AUTH_TOKEN`) and per-`App` OpenTelemetry tracing (`karu[otel]`), and use `karu-contrib[admin]` (`can_operate`, `admin:check --mail=...`, `admin:prune-history`) alongside scheduled upkeep (`workflow:recover`, `workflow:prune`, `ai:prune`).
- **One page design.** Every page Karu ships builds on [`design.md`](design.md): its layout, its navigation for each screen size, its parts and the kolam.
- **Mobile-first UI.** Design every page and package UI for phones first, then enhance for wider screens with `min-width` breakpoints. Keep zero horizontal overflow at `390×844` and `320×640`, `>= 44px` primary touch targets, and `16px` phone inputs, and verify UI changes at mobile viewports with Playwright E2E tests or `python main.py verify --browser`.

## Application structure

The reference keeps one kind of code in each package at the root of the application. Karu uses the same names inside an `app` package, which prevents clashes with other Python modules.

| Reference | Karu | Holds |
| --- | --- | --- |
| `main.go` | `main.py` | Entry point |
| `bootstrap/app.go` | `app/bootstrap.py` | All wiring |
| `routes/{web,api,channels}.go` | `app/routes/{web,api,channels}.py` | Route files |
| `handlers/<resource>/` | `app/handlers/<resource>.py` | Resource handlers |
| `models/` | `app/models/` | Models and their policies |
| `services/services.go` | `app/services.py` | Shared service wiring |
| `commands/`, `commands/schedule.go` | `app/commands/`, `app/commands/schedule.py` | Commands and the schedule |
| `jobs/`, `events/`, `listeners/` | `app/jobs/`, `app/events/`, `app/listeners/` | Background work and events |
| `database/{migrations,schema,seeders,factories}/` | `app/database/{migrations,schema,seeders,factories}/` | Database code |
| `resources/`, `public/`, `storage/` | `resources/`, `public/`, `storage/` | Frontend source, served files, generated files |
| `tests/tests.go`, `tests/feature/` | `tests/conftest.py`, `tests/feature/` | Shared test setup and feature tests |
| `AGENTS.md`, `.agents/skills/` | `AGENTS.md`, `.agents/skills/` | Guidance for coding agents |

Added when an app needs them: `agents/`, `actions/`, `workflows/`, `mails/`, `notifications/`, `features/`, and `rules/`, `roles.py` for the roles of an app with `karu-contrib[teams]`, and `theme.py` for its own theme.

`starter/` and every `karu new` template follow this layout, and the `make:*` commands write to it. `app/database/schema/` appears when `schema:dump` first runs. `karu new` also writes `AGENTS.md` and `.agents/skills/`, and `tests/test_standards.py` checks this layout in every app; `starter/` relies on the one at the root of this repository.

The rules for each kind of file are in the `building-modules` skill, and `contract_app_structure` enforces them with zero exemptions in `starter/` and every scaffold. Official contrib modules in `karu-contrib` follow `building-packages` and are checked with `contract_package`.

## Deliberate differences

| Topic | Reference | Karu | Why |
| --- | --- | --- | --- |
| Foundations | Mostly the standard library | Own spine over established Python packages, chosen by [these rules](#own-code-or-a-package) | Python's strength is its ecosystem |
| Context | `ctx` is the first argument | A `ContextVar` scope for each unit of work | Idiomatic in async Python, with the same isolation |
| Errors | Returned values | Typed exceptions | Idiomatic Python |
| Databases | PostgreSQL, MySQL, MariaDB, SQLite | PostgreSQL and SQLite | Smaller scope for an experiment |
| Localization | JSON files in `lang/` | gettext `.po` files in `locales/`, read with Babel | The standard format and tools in Python, which translators already use |
| Outside services | Drivers for hosted queues, search, mail, SMS, and Slack | First-class PostgreSQL, Redis, and S3-compatible object storage for multi-node scaling; proprietary SaaS integrations stay out of core | Runs locally on one machine with zero external services, scales cleanly across nodes without proprietary lock-in. See [Scope](architecture.md#scope) |
| AI agents | An SDK of its own | Pydantic AI agents, connected to the app by `ai.Karu()` | An established Python library already does the model side well |
| API tokens | A guard that the app gives its own lookup | A table of hashed tokens with scopes, and `via(api_token)` | Every API needs one, and it is easy to get wrong. *Scopes* is the usual word in Python, and `Ability` already names a policy |
| Rows of several tenants | The app filters each query | `orm.TenantOwned` limits the statements of a session, and refuses those it can't limit | A forgotten filter would show one customer the data of another |
| Lost connections | Retries reads and writes once | Retries safe reads, and writes only when marked idempotent | A retried write can be applied twice |
| File size | Split by responsibility, not line count | Split by responsibility, with a tested limit of about 600 lines | Keeps modules reviewable |
| Application verification | Structural tests and manual checks | Built-in `karu.verify` (`python main.py verify`) probing migrations, route refs, CSRF/auth/verified guards, links, and edge-case boundaries | Gives developers and coding agents fast, independent runtime evidence beyond self-written tests |

## Credit

These principles are adapted from the documentation and application guidelines of the framework linked in the [README](../README.md), which is released under the MIT license. Karu is an independent project and is not affiliated with it.
