"""Who changed what in the panel."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from admin_app import Browser, User, app_options, signed_in
from karu import Options, db, workflow
from karu.cache import MemoryStore
from karu.queue import MemoryDriver
from karu.workflow import Workflow, WorkflowContext, workflows_migration
from sqlalchemy import select

from karu_admin import AdminPackage, Resource, anyone
from karu_admin.handlers import history as handlers
from karu_admin.models import AdminChange
from karu_admin.rules import no_one

PAGE = "/admin/history"


class Order(Workflow):
    """Does nothing."""

    name = "order"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any: ...


def _options(url: str = "sqlite+aiosqlite:///:memory:", **rules: Any) -> Options:
    people = Resource(
        User,
        columns=(User.name, User.email),
        fields=(User.name, User.email),
        can_edit=anyone,
        can_delete=anyone,
        can_view=rules.get("can_view", anyone),
    )
    panel = AdminPackage((people,), can_enter=anyone, can_operate=rules.get("can_operate", anyone))
    return dataclasses.replace(
        app_options(
            panel,
            workflows_migration(),
            DB_URL=url,
            QUEUE_DRIVER="memory",
            WORKFLOW_STORE="database",
        ),
        features={"search": True},
        cache_stores={"default": MemoryStore()},
        queue_connections={"memory": MemoryDriver()},
        workflows=(Order,),
    )


@asynccontextmanager
async def _open(*url: str, **rules: Any) -> AsyncGenerator[Browser]:
    async with signed_in(_options(*url, **rules)) as client:
        async with db.session() as session:
            session.add(User(name="Bo", email="bo@example.com", password="x"))
        yield client


async def _changes() -> list[tuple[str, str, str | None, str | None]]:
    async with db.session() as session:
        found = await session.scalars(select(AdminChange).order_by(AdminChange.id))
        return [(c.action, c.target, c.fields, c.user_name) for c in found]


async def test_a_change_of_a_record_is_remembered(database: str) -> None:
    async with _open(database) as client:
        (await client.get(PAGE)).assert_ok().assert_see_text("Nothing was changed here yet.")
        edit = "/admin/data/users/edit/2"
        await client.post(edit, data={"name": "Boris", "email": "bo@example.com"})
        await client.post("/admin/data/users/delete/2")
        ada = "ada@example.com"
        assert await _changes() == [
            ("record.update", "2", "name", ada),
            ("record.delete", "2", None, ada),
        ]
        page = (await client.get(PAGE)).assert_see_text("Changed a record").assert_see(ada)
        page.assert_dont_see("Boris")
        link = f"{PAGE}?section=users&amp;record=2"
        (await client.get("/admin/data/users/show/1")).assert_see(link.replace("=2", "=1"))
        (await client.get(f"{PAGE}?section=users&record=2")).assert_see_text("Deleted a record")
        (await client.get(f"{PAGE}?section=users&record=1")).assert_see_text("Nothing was changed")


async def test_a_change_that_is_refused_is_not_remembered() -> None:
    async with _open() as client:
        taken = {"name": "Bo", "email": "ada@example.com"}
        (await client.post("/admin/data/users/edit/2", data=taken)).assert_status(422)
        same = {"name": "Bo", "email": "bo@example.com"}
        await client.post("/admin/data/users/edit/2", data=same)
        assert await _changes() == []


async def test_what_operators_and_commands_do_is_remembered() -> None:
    async with _open() as client:
        await client.post("/admin/features/search/off")
        await client.post("/admin/cache/default/clear")
        ada = "ada@example.com"
        await client.command().run("admin:grant", "bo@example.com")
        await client.command().run("admin:revoke", "bo@example.com")
        assert await _changes() == [
            ("feature.off", "search", None, ada),
            ("cache.clear", "default", None, ada),
            ("member.grant", "bo@example.com", None, None),
            ("member.revoke", "bo@example.com", None, None),
        ]
        page = (await client.get(PAGE)).assert_see_text("Turned a feature flag off")
        page.assert_see_text("A command").assert_see_text("Let someone into the panel")


async def test_two_people_delete_a_record_at_once(database: str) -> None:
    async with Browser(_options(database)) as client:
        await client.app.migrator().run()  # each request needs a transaction of its own
        async with client.app.scope():
            async with db.session() as session:
                session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
                session.add(User(name="Bo", email="bo@example.com", password="x"))
            client.acting_as(ada)
            with client.without_csrf():
                delete = "/admin/data/users/delete/2"
                done = await asyncio.gather(*(client.post(delete) for _person in range(2)))
            assert sorted(response.status_code for response in done) == [303, 404]
            assert await _changes() == [("record.delete", "2", None, "ada@example.com")]


async def test_only_what_changed_a_workflow_run_is_remembered() -> None:
    async with _open() as client:
        run = await workflow.start(Order)
        cancel, manager = f"/admin/workflows/{run}/cancel", client.app.workflows
        with patch.object(manager.store, "transition_status", side_effect=ConnectionError):
            await client.post(cancel)
        assert await _changes() == []
        await client.post(cancel)
        await client.post(cancel)
        with patch.object(client.app.queue, "dispatch", side_effect=ConnectionError):
            await client.post(f"/admin/workflows/{run}/retry")
        assert [change[0] for change in await _changes()] == ["workflow.cancel", "workflow.retry"]


async def test_an_action_stays_when_it_cannot_be_remembered() -> None:
    async with _open() as client:
        with patch("karu_admin.history._by_user", side_effect=RuntimeError("no table")):
            (await client.post("/admin/features/search/off")).assert_redirect("/admin/features")
        (await client.get("/admin/features")).assert_see_text("search is off for everyone.")


async def test_only_operators_see_it_and_links_follow_the_rules() -> None:
    async with _open(can_view=lambda user: user.name == "Ada") as client:
        await client.post("/admin/data/users/delete/2")
        (await client.get(PAGE)).assert_see('href="/admin/data/users/show/2"')
    async with _open(can_operate=no_one) as client:
        (await client.get(PAGE)).assert_forbidden()
        (await client.get("/admin/data/users/show/1")).assert_dont_see(PAGE)


async def test_it_has_pages_and_is_pruned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handlers, "_PER_PAGE", 2)
    async with _open() as client:
        for _number in range(3):
            await client.post("/admin/features/search/off")
        page = (await client.get(PAGE)).assert_see(f'rel="next" href="{PAGE}?page=2"')
        assert page.text.count("<tr>") == 3
        (await client.get(f"{PAGE}?page=2")).assert_see(f'rel="prev" href="{PAGE}?page=1"')
        client.travel(timedelta(days=31))
        await client.post("/admin/features/search/on")
        done = await client.command().run("admin:prune-history", "--days=30")
        assert "Deleted 3 old entries" in done.output
        assert [change[0] for change in await _changes()] == ["feature.on"]
