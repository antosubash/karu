"""The runs of workflows, and what an admin can do about them."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

import pytest
from admin_app import Browser, app_options, signed_in
from karu import workflow
from karu.queue import MemoryDriver, Worker
from karu.workflow import Workflow, WorkflowContext, workflows_migration

from karu_admin import AdminPackage, anyone
from karu_admin.handlers import workflows as handlers
from karu_admin.rules import no_one

PAGE = "/admin/workflows"
fails: list[bool] = []


class Order(Workflow):
    """Charges, and waits until the parcel is packed."""

    name = "order"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.step("charge", _charge)
        await ctx.wait_for_signal("packed")
        return {"number": 7, "api_token": "t0ps3cret"}


class Shop(Workflow):
    """Starts an order."""

    name = "shop"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child(Order)


class Fetch(Workflow):
    """Has a password in the name of a step."""

    name = "fetch"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.step("fetch https://ada:hunter2@example.com", _charge)
        await ctx.wait_for_signal("done")


async def _charge() -> str:
    if fails and fails.pop(0):
        raise workflow.FatalStepError("card refused, password=hunter2")
    return "st3p-result"


@asynccontextmanager
async def _open(
    can_operate: Any = anyone, workflows: Any = (Order, Shop, Fetch), **env: str
) -> AsyncGenerator[Browser]:
    values = {"DB_URL": "sqlite+aiosqlite:///:memory:", "QUEUE_DRIVER": "memory", **env}
    options = app_options(
        AdminPackage(can_enter=anyone, can_operate=can_operate),
        workflows_migration(),
        WORKFLOW_STORE="database",
        **values,
    )
    options = dataclasses.replace(
        options, workflows=workflows, queue_connections={"memory": MemoryDriver()}
    )
    fails.clear()
    async with signed_in(options) as client:
        yield client


async def _work(client: Browser) -> None:
    await Worker(client.app.queue, stop_when_empty=True, log_jobs=False).run()


async def test_a_run_is_shown_from_start_to_end(database: str) -> None:
    async with _open(DB_URL=database) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_ok().assert_see_text("No runs here.")
        run = await workflow.start(Order, {"book": "Dune", "card_token": "t0ps3cret"})
        (await client.get(PAGE)).assert_see(f'href="{PAGE}/{run}"').assert_see("Queued")
        await _work(client)
        (await client.get(PAGE)).assert_see("Waiting · packed")
        page = (await client.get(f"{PAGE}/{run}")).assert_ok().assert_see("Dune")
        page.assert_see("charge").assert_dont_see("st3p-result").assert_dont_see("t0ps3cret")
        page.assert_see("Step done").assert_see_text("Queues the run again")
        page.assert_see("Cancel this run").assert_see("Continue")

        await workflow.signal(run, "packed")
        await _work(client)
        page = (await client.get(f"{PAGE}/{run}")).assert_see("Done").assert_see("Ended at")
        page.assert_see("&#34;number&#34;: 7").assert_dont_see("t0ps3cret")
        page.assert_dont_see("Cancel this run").assert_dont_see("Continue")
        (await client.post(f"{PAGE}/{run}/cancel")).assert_redirect(f"{PAGE}/{run}")
        (await client.get(f"{PAGE}/{run}")).assert_see_text("The run had ended already.")


async def test_a_failed_run_goes_on(database: str) -> None:
    async with _open(DB_URL=database) as client:
        fails.append(True)
        run = await workflow.start(Order)
        await _work(client)
        for address in (PAGE, f"{PAGE}/{run}"):
            page = (await client.get(address)).assert_see("card refused")
            page.assert_dont_see("hunter2")
        (await client.post(f"{PAGE}/{run}/retry")).assert_redirect(f"{PAGE}/{run}")
        (await client.get(f"{PAGE}/{run}")).assert_see_text(
            "The run is queued to continue"
        ).assert_see("Queued")
        await _work(client)
        (await client.get(f"{PAGE}/{run}")).assert_see("Waiting · packed")


async def test_a_run_is_cancelled_and_a_done_one_cannot_go_on() -> None:
    async with _open() as client:
        shop = await workflow.start(Shop)
        await _work(client)
        page = (await client.get(PAGE)).assert_see("shop").assert_see("order")
        (child,) = [run for run in await workflow.list_runs() if run.name == "order"]
        page = await client.get(f"{PAGE}/{child.id}")
        page.assert_see(f'href="{PAGE}/{shop}"')
        (await client.post(f"{PAGE}/{child.id}/cancel")).assert_redirect(f"{PAGE}/{child.id}")
        page = (await client.get(f"{PAGE}/{child.id}")).assert_see_text("The run is cancelled.")
        page.assert_see("Continue")

        done = await workflow.start(Order)
        await workflow.signal(done, "packed")
        await _work(client)
        await client.post(f"{PAGE}/{done}/retry")
        (await client.get(f"{PAGE}/{done}")).assert_see_text("The run can't continue")


@pytest.mark.parametrize("run_id", ["order/42", "..", "50%2F"])
async def test_odd_ids_and_secrets_in_names(run_id: str) -> None:
    async with _open() as client:
        await workflow.start(Fetch, run_id=run_id)
        await _work(client)
        page = await client.get(PAGE)
        found = re.search(rf'href="({PAGE}/[^"?]+)"', page.text)
        assert found is not None
        page = (await client.get(found.group(1))).assert_ok().assert_see("fetch https://")
        page.assert_dont_see("hunter2").assert_see(f'action="{found.group(1)}/cancel"')
        (await client.post(f"{found.group(1)}/cancel")).assert_redirect(found.group(1))
        assert (await workflow.status(run_id)).status == "cancelled"


async def test_a_queue_that_is_down_leaves_a_run_that_can_continue() -> None:
    async with _open() as client:
        shop = await workflow.start(Shop)
        await _work(client)
        (child,) = [run for run in await workflow.list_runs() if run.name == "order"]
        driver, address = client.app.queue.use("memory"), f"{PAGE}/{child.id}"
        for action, status, left in (
            ("cancel", "Cancelled", "only the run that waits for it"),
            ("retry", "Queued", "continue it again later"),
        ):
            with patch.object(driver, "push", side_effect=ConnectionError):
                (await client.post(f"{address}/{action}")).assert_redirect(address)
            page = (await client.get(address)).assert_see_text("The queue didn't answer.")
            page.assert_see_text(left).assert_see(status).assert_see("Continue")
        await client.post(f"{address}/retry")
        await _work(client)
        (await client.get(address)).assert_see("Waiting · packed")
        (await client.get(f"{PAGE}/{shop}")).assert_see("Continue")


async def test_the_list_is_filtered_and_has_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handlers, "_PER_PAGE", 2)
    async with _open() as client:
        for _number in range(3):
            await workflow.start(Order)
        page = (await client.get(PAGE)).assert_see(f'rel="next" href="{PAGE}?page=2"')
        assert page.text.count("<tr>") == 3
        page.assert_dont_see('rel="prev"')
        page = (await client.get(f"{PAGE}?page=2")).assert_see(f'rel="prev" href="{PAGE}"')
        assert page.text.count("<tr>") == 2
        page.assert_dont_see('rel="next"')
        page = await client.get(f"{PAGE}?status=pending")
        page.assert_see(f'href="{PAGE}?status=pending&amp;page=2"')
        (await client.get(f"{PAGE}?status=failed")).assert_see_text("No runs here.")
        (await client.get(f"{PAGE}?status=nonsense&page=999999999999999999")).assert_ok()


async def test_an_app_without_workflows_and_flags_has_no_pages_for_them() -> None:
    options = app_options(
        AdminPackage(can_enter=anyone, can_operate=anyone),
        WORKFLOW_STORE="database",
        FEATURE_STORE="database",
    )
    async with signed_in(options) as client:
        for path in (PAGE, f"{PAGE}/1", "/admin/features"):
            (await client.get(path)).assert_not_found()
        for path in (f"{PAGE}/1/retry", f"{PAGE}/1/cancel", "/admin/features/search/on"):
            (await client.post(path)).assert_not_found()


async def test_who_sees_workflows() -> None:
    async with _open(workflows=()) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
    async with _open(can_operate=no_one) as client:
        run = await workflow.start(Order)
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
        for address in (PAGE, f"{PAGE}/{run}"):
            (await client.get(address)).assert_forbidden()
        for action in ("retry", "cancel"):
            (await client.post(f"{PAGE}/{run}/{action}")).assert_forbidden()
        assert (await workflow.status(run)).status == "pending"
    async with _open() as client:
        (await client.get(f"{PAGE}/nothing")).assert_not_found()
