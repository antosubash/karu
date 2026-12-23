# Karu Principles

Karu is a learning experiment: how far can [Laravel for Go](https://github.com/laravel/go-framework) be carried into Python, and how good can the result be? Laravel for Go is the reference for what Karu does, how it is organized, and how it should feel to use. This document records the principles Karu takes from it, how each one reads in Python, and where Karu deliberately differs.

Use it to settle design questions. `AGENTS.md` holds the binding engineering rules, and [`implementation-plan.md`](implementation-plan.md) holds the original subsystem mapping.

Reference baseline: `go-framework` and `go` at `v0.5.0` (2026-12-22). The implementation plan was written against `v0.4.0`.

## How to use the reference

1. Before designing or changing a feature, read the matching guide in [`go-framework/docs`](https://github.com/laravel/go-framework/tree/0.x/docs) and its Go source. Do not work from memory of Laravel for PHP.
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

## Application structure

Laravel for Go keeps one kind of code in each package at the root of the application. Karu uses the same names inside an `app` package, which prevents clashes with other Python modules.

| Laravel for Go | Karu | Holds |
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

Added when an app needs them: `actions/`, `workflows/`, `mails/`, `notifications/`, `features/`, `policies/`, and `rules/`.

`starter/` and every `karu new` template follow this layout, and the `make:*` commands write to it. `app/database/schema/` appears when `schema:dump` first runs. `karu new` also writes `AGENTS.md` for the full-stack template; `starter/` relies on the one at the root of this repository.

One known exception: the `auth` handler in `starter/` uses `register`, `login`, `me`, and `logout` rather than the standard actions.

## Deliberate differences

| Topic | Laravel for Go | Karu | Why |
| --- | --- | --- | --- |
| Foundations | Mostly the standard library | Own spine over established Python engines | Python's strength is its ecosystem |
| Context | `ctx` is the first argument | A `ContextVar` scope for each unit of work | Idiomatic in async Python, with the same isolation |
| Errors | Returned values | Typed exceptions | Idiomatic Python |
| Databases | PostgreSQL, MySQL, MariaDB, SQLite | PostgreSQL and SQLite | Smaller scope for an experiment |
| Lost connections | Retries reads and writes once | Retries safe reads, and writes only when marked idempotent | A retried write can be applied twice |
| File size | Split by responsibility, not line count | Split by responsibility, with a tested limit of about 600 lines | Keeps modules reviewable |

## Credit

These principles are adapted from the documentation and application guidelines of [Laravel for Go](https://github.com/laravel/go), copyright Laravel Holdings Inc., released under the MIT license. Karu is an independent project and is not affiliated with Laravel.
