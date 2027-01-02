# Durable Workflows

`karu.workflow` runs multi-step, long-lived operations that survive worker restarts, pauses, human approvals, and transient failures. Workflows execute on `karu.queue` workers and record every completed step in a store so interrupted runs replay deterministically from where they left off.

## Setup

1. **Add the workflow tables migration** (required for `WORKFLOW_STORE=database`, the default outside tests):

   ```python
   from karu.workflow import workflows_migration

   MIGRATIONS = (
       ...,
       workflows_migration(),
   )
   ```

   Or call `await create_workflow_tables(schema)` inside an existing migration. In tests (`read_testing_env()`), `WORKFLOW_STORE` defaults to `"memory"` (`MemoryWorkflowStore`).

2. **Use a persistent queue driver** (`QUEUE_DRIVER=database` or `QUEUE_DRIVER=redis`). Sleeps and signal timeouts rely on delayed jobs, which the default `sync` driver cannot delay (a sleeping workflow on `sync` logs a warning and stays `waiting` until `workflow:recover` runs).

3. **Register your workflows** on `Options(workflows=WORKFLOWS)` or via `registrar.workflow(OrderWorkflow)`. Generate a new workflow stub with:

   ```bash
   uv run python main.py make:workflow OrderWorkflow
   ```

## Writing a Workflow

Subclass `Workflow`, give it a stable `name`, and put every side effect or non-deterministic call inside `ctx` primitives:

```python
from datetime import timedelta
from typing import Any

from karu.workflow import StepFailedError, Workflow, WorkflowContext


class OrderWorkflow(Workflow):
    name = "orders.fulfill"
    queue = "workflows"  # optional; falls back to WORKFLOW_QUEUE, then QUEUE_DEFAULT

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        trace_id = await ctx.uuid()
        started_at = await ctx.now()

        try:
            receipt = await ctx.step(
                "charge",
                lambda: charge_card(payload["order_id"]),
                tries=3,
                backoff=[10, 60],
                timeout=30,
            )
        except StepFailedError:
            receipt = await ctx.step("invoice", lambda: send_invoice(payload["order_id"]))

        await ctx.sleep(timedelta(minutes=5))
        approval = await ctx.wait_for_signal("approved", timeout=timedelta(hours=24))
        return {
            "trace_id": trace_id,
            "started_at": started_at.isoformat(),
            "receipt": receipt,
            "approval": approval,
        }
```

Start, signal, inspect, or cancel runs inside any `UnitScope` using `karu.workflow` helpers (or `app.workflows`):

```python
from karu import workflow

run_id = await workflow.start(OrderWorkflow, {"order_id": 42})
await workflow.signal(run_id, "approved", {"by": "ada@example.com"})
current = await workflow.status(run_id)
await workflow.cancel(run_id)
```

## `WorkflowContext` Primitives

| Method | Purpose |
| --- | --- |
| `await ctx.step(name, fn, *, tries=1, backoff=None, timeout=3600)` | Runs `fn` once, persists its JSON result, and returns the cached result on replay. |
| `ctx.fatal(message)` / `karu.workflow.fatal(message)` | Immediately fails the current step without remaining retries. |
| `await ctx.parallel(*branches, key=None)` | Runs concurrent leaf branches and caches each branch result independently. |
| `await ctx.sleep(duration, *, key=None)` | Suspends the run and schedules a delayed `RunWorkflowJob`. |
| `await ctx.wait_for_signal(name, *, timeout=None, key=None)` | Suspends until `workflow.signal(run_id, name, payload)` arrives, or raises `WorkflowTimeoutError`. |
| `ctx.inbox(signal_name, schema=...)` | Typed signal channel (`Inbox[T]`) supporting `await inbox.receive(timeout=...)` and `await inbox.drain()`. |
| `await ctx.claim_token(signal_name, *, ttl=..., key=None)` | Creates an HMAC-SHA256 signed token verified via `verify_claim_token()` / `resume_with_token()`. |
| `await ctx.resume_url(signal_name, value, *, label=..., ttl=..., key=None)` | Creates a signed HTTP resume link for emails (requires `resume_routes(router)`). |
| `await ctx.child(ChildWorkflow, payload, *, key=None)` | Starts a durable child workflow and wakes the parent when it finishes. |
| `await ctx.now(*, key=None)` / `await ctx.uuid(*, key=None)` | Deterministic UTC timestamp and UUID recorded in history. |

## Determinism Rules

Because workflows replay from the top of `run()` whenever they resume, follow these rules:

- **Give every step a unique name.** Reusing a step name in one run fails the run. Inside loops, include an index or identifier (`f"remind:{day}"`). The same applies to explicit `key=` arguments on `sleep`, `wait_for_signal`, `receive`, `drain`, `claim_token`, `resume_url`, `child`, `now`, and `uuid`. Names inside a nested step or a `parallel` branch are scoped separately.
- **Keep I/O inside async steps.** Step timeouts (`timeout=3600` by default) cannot interrupt a blocking sync function. Code outside steps fails the run if an hour passes without a step. Never wrap `ctx.step()` in `asyncio.timeout()`: it leaves no history entry and causes duplicate execution on replay.
- **Make steps idempotent.** If a worker dies after a side effect completes but before the history row commits, the step runs again on another worker.
- **No `ctx` calls inside DB transactions.** Open `db.transaction()` or `db.session()` *inside* a step function, never around a `ctx.*` call; rolling back a transaction would also undo workflow history.
- **Wait for one thing at a time.** `sleep`, `wait_for_signal`, `child`, and long backoffs suspend the entire workflow. Never put multiple waits side by side in `asyncio.gather()` or a `TaskGroup`; use separate `ctx.child()` workflows instead. `ctx.parallel()` refuses branches that suspend.
- **Explicit `key=` in concurrent tasks.** Sequential `ctx.parallel()` calls are auto-numbered. Any `ctx.parallel()` inside `asyncio.gather()`, `asyncio.create_task()`, or a `TaskGroup` **must** pass an explicit `key=` (not a plain number). Do not hold an `asyncio.Lock` or `Semaphore` across a `ctx` call.
- **Migrating in-flight runs when adding `key=`.** If you add `key=` to an existing workflow with active runs, pass the old auto-number as the key (`key="1"` for `parallel:1`) for *every* `parallel` call in that workflow or step (inspect saved keys with `workflow:inspect`), then run `workflow:retry` if needed.

## Retries, Errors, and Compensation

- **Retries and backoff:** When `backoff` waits 5 seconds or more, the worker releases the run and schedules a delayed retry job. Shorter backoffs (or backoffs inside nested steps / `parallel` branches / non-delayable drivers) sleep on the worker. A try interrupted by a dead worker does not count against `tries`.
- **`StepFailedError` is recorded in history:** Once a step exhausts `tries` or calls `ctx.fatal()`, Karu records the failure and raises `StepFailedError` (with `.step`, `.error`, `.fatal`) on that turn and every future replay, so `except StepFailedError:` compensation branches always replay identically. Always catch `StepFailedError`, not the step's original exception class.
- **Failed children and `workflow:retry`:** A failed child raises `WorkflowError`. `workflow:retry` re-runs only the step, branch, child, or timed-out wait that ended the run (leaving already-handled failures intact). If your `except StepFailedError:` block re-raises your own exception, chain it (`raise MyError(...) from err`) to let `workflow:retry` retry the original step, or omit `from` if you already compensated earlier steps.
- **Cancelling:** `workflow.cancel(run_id)` lets any active step finish and starts nothing after it. Child workflows are not automatically cancelled; cancel them separately.

## Signals, Typed Inboxes, and Email Resume Links

### Typed Signal Inboxes

```python
from pydantic import BaseModel


class ApprovalSignal(BaseModel):
    approved: bool
    reviewer: str


async def wait_for_review(ctx: WorkflowContext) -> ApprovalSignal:
    inbox = ctx.inbox("review", schema=ApprovalSignal)
    return await inbox.receive(timeout=timedelta(days=2))
```

`inbox.drain()` returns all queued signals for that name. If an invalid payload causes `receive()` or `drain()` to fail validation, `workflow:retry` drops the bad signal so the run can continue.

### Signed Resume Links (`ctx.resume_url`)

Generate one-click approval links safe against email scanners (which prefetch `GET` URLs):

```python
from karu.workflow import Workflow, WorkflowContext, resume_routes
from karu.routing import Router


class ExpenseWorkflow(Workflow):
    name = "expenses.approve"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        approve = await ctx.resume_url(
            "decision", "approved", label="Approve", ttl=timedelta(days=3)
        )
        reject = await ctx.resume_url("decision", "rejected", label="Reject", ttl=timedelta(days=3))
        await ctx.step("email", lambda: send_approval_email(payload, approve, reject))
        return await ctx.wait_for_signal("decision", timeout=timedelta(days=3))


def api_routes(r: Router) -> None:
    resume_routes(r)  # mounts GET + POST /workflows/resume (or pass path="/approvals")
```

How resume links work:

- `GET` renders a confirmation page with one button (`label`) and changes nothing. Submitting the button sends `POST`, resumes the workflow, and answers `202`.
- Invalid or expired tokens answer `403`; ended or missing runs answer `404`.
- Anyone holding the link can use it while the run is active and can read the value inside it. Use a distinct signal name for each wait in a workflow, and put sensitive approvals behind an authenticated page instead.
- To render your own page, name a route `workflow.resume` and call `await karu.workflow.resume_with_link(request.query_params.get("token", ""))` on `POST` (never put `{token}` in the URL path, because paths are logged while query strings are not).

## Querying Runs, Events, and Operations

### Programmatic Queries and Events

- `await workflow.runs(RunFilter(workflow_name="orders.fulfill", status="failed", limit=50))` returns `RunSummary` items.
- `await workflow.status(run_id)` returns a `WorkflowRun` with `status`, `result`, and `error` attributes — `run.result` is already decoded from JSON (there is no `decode_result()`).
- `await workflow.list_runs(...)`, `await workflow.count_runs(workflow_name=..., status=..., updated_since=...)`, and `await workflow.history(run_id)` (returns `list[WorkflowEvent]` with `seq`, `run_id`, `kind`, `key`, `payload_json`, `decode_payload()`, and `created_at`).
- Terminal lifecycle events: `RunCompleted`, `RunFailed` (with `.error`), and `RunCancelled` (with `.reason`), each carrying `.run_id`, `.workflow_name`, and `.duration_ms`. Listen with `r.listen(RunFailed, notify_ops)`.

### Worker Leases, Recovery, and Scheduled Upkeep

A worker leases a run for 60 seconds and renews the lease while active. If a worker dies or a queue job is lost, `workflow:recover` re-queues overdue runs (pending runs, due timers, arrived signals, expired leases, and parents whose child finished).

Schedule both upkeep commands in `app/commands/schedule.py`:

```python
from karu.schedule import Schedule


def register(s: Schedule) -> None:
    s.command("workflow:recover").every_five_minutes()
    s.command("workflow:prune").daily()
```

When deploying a new workflow class, deploy updated workers *before* web processes start dispatching runs of it (otherwise an older worker fails the unknown workflow, which you can later resume with `workflow:retry`). If the queue is temporarily down, `start()` and `signal()` still persist the run/signal to the workflow store so `workflow:recover` picks it up.

### CLI Commands

| Command | Purpose |
| --- | --- |
| `workflow:list [--status=<status>] [--limit=50]` | List workflow runs |
| `workflow:inspect <run_id>` | Show run metadata, payload, result, and replay history, without secrets |
| `workflow:cancel <run_id>` | Cancel an active run |
| `workflow:retry <run_id>` | Retry a failed, cancelled, or stranded run |
| `workflow:recover` | Re-queue runs overdue by more than a minute |
| `workflow:prune [--hours=24]` | Delete finished runs older than `--hours` (children kept while parent exists) |

## Testing Workflows

Use `client.fake_workflows()` to assert workflow dispatches without executing them, or run them end to end on `MemoryWorkflowStore` / `DatabaseWorkflowStore`:

```python
from karu.testing import TestClient


async def test_checkout_starts_workflow(client: TestClient) -> None:
    with client.fake_workflows() as wf:
        (await client.post_json("/api/orders", {"amount": 2500})).assert_created()
    wf.assert_started(OrderWorkflow)
```

Also available on `WorkflowFake`: `assert_not_started`, `assert_signaled`, `assert_cancelled`, `assert_count`, plus `.started` (`(run_id, workflow_name, payload)` tuples), `.signaled` (`(run_id, signal_name, payload)` tuples), and `.cancelled` (run IDs). When writing a custom `WorkflowStore`, verify it with `karu.testing.contracts.contract_workflow_store`.
