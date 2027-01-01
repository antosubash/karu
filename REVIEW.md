# Review instructions

Review each pull request once in full, for bugs, maintainability and code reuse. The rules of the project are in [`RULES.md`](RULES.md) and [`AGENTS.md`](AGENTS.md); this file says how to judge a change against them.

## What Important means here

Apps are built on Karu, so a mistake here reaches every one of them. Mark a finding Important only if the change:

- gives a wrong result, crashes, hangs, or loses or repeats work in a case an app can reach, including concurrent requests, cancelled tasks and retries;
- weakens security: leaks a secret, a hidden field or another user's data, or lets a failed check pass;
- can lose stored data, or breaks a database an app already has;
- breaks a public API or default without a `CHANGELOG.md` entry;
- breaks a binding rule in [`RULES.md`](RULES.md) or [`AGENTS.md`](AGENTS.md), such as adding global state or a wrapper that only renames a package;
- ships a UI that is not mobile-first: lacks `<meta name="viewport">`, uses a desktop-only layout, overflows horizontally at `390×844` or `320×640`, clips or hides primary controls on phones, or adds/changes a UI without mobile-viewport browser test coverage;
- copies logic that Karu or an installed package already provides, where the copies can drift apart.

In documentation, Important means that it tells the reader something untrue.

Everything else is a Nit at most, including naming, wording, style and optional refactoring. A bug that is older than the pull request is Pre-existing.

## Evidence

- Give the file and line, and the input or sequence of events that goes wrong. If you can't, leave the finding out.
- Name the type of bug, and list every other place in the change that has it, so that all of them are fixed at once.
- Report at most five Nits.
- If nothing is Important, say so plainly.

## Do not report

- What CI already checks: ruff, formatting, types, file length, the imports that `tests/quality/test_maintainability_invariants.py` bans (`AGENTS.md` bans more, so do report those), and whether the skills in `starter/` and the starter template match.
- Lockfiles (`uv.lock`, `pnpm-lock.yaml`) and build output.
- Test code that breaks a production rule on purpose.
- A difference from the reference framework that [`docs/principles.md`](docs/principles.md#deliberate-differences) records.
- A finding that was already raised on the pull request, unless its fix is wrong.

## Always check

- A bug fix has a test that fails without it.
- New behavior in a subsystem is also in its fake in `karu.testing` and its contract tests.
- Database code works on both SQLite and PostgreSQL.
- Blocking work stays off the event loop, and a cancelled task releases what it holds.
- The current time comes from `karu.dates.now()`.
- Any UI change (Jinja templates, CSS, React/Inertia pages, or package UIs) is mobile-first (phone-first base styles scaled up with `min-width` breakpoints, `<meta name="viewport">`, zero horizontal overflow at `390×844`, `>= 44px` primary touch targets, `>= 16px` phone inputs, responsive tables/toolbars) and includes mobile-viewport Playwright E2E coverage (or `karu.verify --browser`).
- A new page, or a new layout of a page, follows the rules in [`docs/design.md`](docs/design.md#rules), and its table of pages is up to date.
- The bundled guides in `packages/karu/src/karu/docs/` and `CHANGELOG.md` match a change that users can see.

## Rounds

- Only Important findings block a merge. Fix them all, including every other case of the same type of bug, then review again.
- Rounds two and three look only at what changed since the last round. Stop at the first round with no Important findings.
- If Important findings remain after round three, stop. Rethink the approach or split the pull request.
- Fix a Nit or a Pre-existing finding if it is cheap, or open an issue. Never describe an unfixed security hole in a public issue, comment or pull request; tell the maintainer privately.
