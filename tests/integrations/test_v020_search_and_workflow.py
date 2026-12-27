"""Tests for workflow tracing spans and karu.search auto-sync, query(), where_eq_if(), Decimal."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import MISSING
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, db, orm
from karu import search as karu_search
from karu.config.env import read_testing_env
from karu.migrate import Migration
from karu.queue import MemoryDriver, Worker
from karu.schema import Schema
from karu.search import MemorySearchEngine, without_syncing_to_search
from karu.search.types import flatten_searchable_text
from karu.tracing import RecordingTracer
from karu.workflow import Workflow, WorkflowContext

# --- Workflow tracing spans ---


class _TwoStepWorkflow(Workflow):
    name = "orders.two_step"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
        val = await ctx.step("fetch", lambda: payload["x"] + 1)
        await ctx.wait_for_signal("go")
        final = await ctx.step("finalize", lambda: val * 2)
        return {"result": final}


class _FailingStepWorkflow(Workflow):
    name = "orders.failing_step"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        del payload

        def _boom() -> None:
            raise RuntimeError("step exploded")

        return await ctx.step("explode", _boom)


async def test_workflow_emits_run_and_step_tracing_spans() -> None:
    tracer = RecordingTracer()
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "sync"}),
            tracer=tracer,
            workflows=(_TwoStepWorkflow,),
        )
    )
    try:
        async with app.scope():
            run_id = await app.workflows.start(_TwoStepWorkflow, {"x": 4})
            first_turn = await app.workflows.status(run_id)
            assert first_turn.status == "waiting"

            # First turn executed workflow.run + workflow.step(fetch)
            names_1 = [s.name for s in tracer.spans]
            assert "workflow.run" in names_1
            assert "workflow.step" in names_1
            step_spans_1 = [s for s in tracer.spans if s.name == "workflow.step"]
            assert [s.attributes["karu.workflow.step"] for s in step_spans_1] == ["fetch"]
            run_spans_1 = [s for s in tracer.spans if s.name == "workflow.run"]
            assert run_spans_1[-1].attributes["karu.workflow.status"] == "waiting"

            # Signal resumes workflow: fetch is replayed (no duplicate step span), finalize runs
            await app.workflows.signal(run_id, "go", {"ok": True})
            done = await app.workflows.status(run_id)
            assert done.status == "completed"
            assert done.result == {"result": 10}

            step_spans_all = [s for s in tracer.spans if s.name == "workflow.step"]
            assert [s.attributes["karu.workflow.step"] for s in step_spans_all] == [
                "fetch",
                "finalize",
            ]
            run_spans_all = [s for s in tracer.spans if s.name == "workflow.run"]
            assert len(run_spans_all) == 2
            assert run_spans_all[-1].attributes["karu.workflow.status"] == "completed"
    finally:
        await app.close()


async def test_workflow_step_failure_records_exception_on_spans() -> None:
    tracer = RecordingTracer()
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "sync"}),
            tracer=tracer,
            workflows=(_FailingStepWorkflow,),
        )
    )
    try:
        async with app.scope():
            run_id = await app.workflows.start(_FailingStepWorkflow, {})
            run = await app.workflows.status(run_id)
            assert run.status == "failed"

            step_span = next(s for s in tracer.spans if s.name == "workflow.step")
            run_span = next(s for s in tracer.spans if s.name == "workflow.run")
            assert len(step_span.exceptions) == 1
            assert isinstance(step_span.exceptions[0], RuntimeError)
            assert len(run_span.exceptions) == 1
            assert run_span.attributes["karu.workflow.status"] == "failed"
    finally:
        await app.close()


async def test_workflow_runs_cleanly_with_tracing_disabled() -> None:
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "sync", "TRACING_ENABLED": "false"}),
            workflows=(_TwoStepWorkflow,),
        )
    )
    try:
        async with app.scope():
            run_id = await app.workflows.start(_TwoStepWorkflow, {"x": 2})
            await app.workflows.signal(run_id, "go")
            run = await app.workflows.status(run_id)
            assert run.status == "completed"
            assert run.result == {"result": 6}
    finally:
        await app.close()


# --- Search auto-sync, where_eq_if(), query(), Decimal ---


async def _create[M](kind: type[M], values: dict[str, Any]) -> M:
    async with db.session() as s:
        s.add(row := kind(**values))
    return row


async def _save(row: Any) -> None:
    async with db.session() as s:
        s.add(row)


async def _delete(row: Any) -> None:
    async with db.session() as s:
        await s.delete(row)


class _Base(orm.Model, DeclarativeBase):
    pass


class _Product(_Base):
    __tablename__ = "search_products"

    name: Mapped[str]
    category: Mapped[str]
    price: Mapped[int]
    id: Mapped[int] = mapped_column(primary_key=True, init=False)

    @classmethod
    def searchable_as(cls) -> str:
        return "products"

    def search_key(self) -> str:
        return str(self.id)

    def to_searchable_array(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "name": self.name,
            "category": self.category,
            "price": self.price,
        }


async def _products_up(s: Schema) -> None:
    await s.create(
        "search_products",
        lambda t: (t.id(), t.string("name"), t.string("category"), t.integer("price")),
    )


async def test_search_model_auto_sync_direct_and_without_syncing(tmp_path: Path) -> None:
    db_path = tmp_path / "search_sync.db"
    app = App(
        Options(
            env=read_testing_env(
                {"DB_URL": f"sqlite+aiosqlite:///{db_path}", "SEARCH_DRIVER": "memory"}
            ),
            migrations=(Migration("001_products", up=_products_up),),
            searchable_models=(_Product,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()

            # Created -> auto-indexed
            p = await _create(
                _Product, {"name": "Espresso Machine", "category": "coffee", "price": 299}
            )
            res = (
                await karu_search.query(_Product, "espresso")
                .where_eq_if("category", "coffee")
                .get()
            )
            assert res.total == 1
            assert res.hits[0].id == str(p.id)

            # where_eq_if ignores None and omitted form fields, and applies the rest (including 0)
            for skipped in (None, MISSING):
                res_skip = await karu_search.query(_Product).where_eq_if("category", skipped).get()
                assert res_skip.total == 1
            res_zero = await karu_search.query(_Product).where_eq_if("price", 0).get()
            assert res_zero.total == 0

            # Updated -> auto-reindexed
            p.name = "Pro Espresso Grinder"
            await _save(p)
            res_upd = await karu_search.query(_Product, "grinder").get()
            assert res_upd.total == 1

            # without_syncing_to_search() suppresses auto-indexing
            with without_syncing_to_search():
                hidden = await _create(
                    _Product, {"name": "Hidden Kettle", "category": "tea", "price": 50}
                )
            res_hidden = await karu_search.query(_Product, "kettle").get()
            assert res_hidden.total == 0
            assert hidden.id is not None

            # Deleted -> auto-removed
            await _delete(p)
            res_del = await karu_search.query(_Product, "grinder").get()
            assert res_del.total == 0
    finally:
        await app.close()


async def test_search_model_auto_sync_queued(tmp_path: Path) -> None:
    import dataclasses

    db_path = tmp_path / "search_sync_q.db"
    mem_queue = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{db_path}",
                    "QUEUE_DRIVER": "memory",
                    "SEARCH_DRIVER": "memory",
                }
            ),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, search=dataclasses.replace(cfg.search, queue="search-idx")
            ),
            queue_connections={"memory": mem_queue},
            migrations=(Migration("001_products", up=_products_up),),
            searchable_models=(_Product,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            p = await _create(_Product, {"name": "Queued Mug", "category": "cups", "price": 15})
            # Not indexed synchronously yet; queued onto 'search-idx'
            assert (await karu_search.query(_Product, "mug").get()).total == 0
            assert await mem_queue.size("search-idx") == 1

            worker = Worker(
                app.queue,
                queues=("search-idx",),
                stop_when_empty=True,
                log_jobs=False,
            )
            await worker.run()
            assert (await karu_search.query(_Product, "mug").get()).total == 1

            await _delete(p)
            assert await mem_queue.size("search-idx") == 1
            await worker.run()
            assert (await karu_search.query(_Product, "mug").get()).total == 0
    finally:
        await app.close()


def test_search_decimal_flattening() -> None:
    text = flatten_searchable_text(
        {
            "title": "Coffee Beans",
            "price": Decimal("19.99"),
            "nested": {"tax": Decimal("2.50")},
        },
        vector_field="embedding",
    )
    assert "19.99" in text
    assert "2.50" in text


@dataclass
class _PlainItem:
    id: str
    title: str

    @classmethod
    def searchable_as(cls) -> str:
        return "plain"

    def search_key(self) -> str:
        return self.id

    def to_searchable_array(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title}


async def test_search_module_query_helper_with_engine() -> None:
    app = App(Options(env=read_testing_env(), search_engine=MemorySearchEngine()))
    try:
        async with app.scope():
            await karu_search.index(_PlainItem("1", "Karu Search"))
            res = await karu_search.query("plain", "karu").where_eq_if("id", "1").get()
            assert res.total == 1
    finally:
        await app.close()


class _SoftProduct(orm.SoftDeletes, _Base):
    __tablename__ = "soft_products"

    name: Mapped[str]
    id: Mapped[int] = mapped_column(primary_key=True, init=False)

    @classmethod
    def searchable_as(cls) -> str:
        return "soft_products"

    def search_key(self) -> str:
        return str(self.id)

    def to_searchable_array(self) -> dict[str, Any]:
        return {"id": str(self.id), "name": self.name}


async def _soft_products_up(s: Schema) -> None:
    await s.create(
        "soft_products",
        lambda t: (t.id(), t.string("name"), t.soft_deletes_tz()),
    )


async def test_search_direct_sync_defers_until_commit_and_honors_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "search_tx.db"
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{db_path}",
                    "SEARCH_DRIVER": "memory",
                }
            ),
            migrations=(Migration("001_products", up=_products_up),),
            searchable_models=(_Product,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            existing = await _create(
                _Product, {"name": "Committed Grinder", "category": "coffee", "price": 100}
            )
            assert (await karu_search.query(_Product, "committed").get()).total == 1

            # Rolled-back create, update, and delete must not pollute the search index
            with pytest.raises(RuntimeError, match="boom"):
                async with app.db.transaction():
                    await _create(
                        _Product, {"name": "Phantom Kettle", "category": "tea", "price": 40}
                    )
                    existing.name = "Phantom Renamed"
                    await _save(existing)
                    await _delete(existing)
                    raise RuntimeError("boom")

            assert (await karu_search.query(_Product, "phantom").get()).total == 0
            assert (await karu_search.query(_Product, "committed").get()).total == 1

            # without_syncing_to_search() inside a committed transaction suppresses syncing
            async with app.db.transaction():
                with without_syncing_to_search():
                    await _create(
                        _Product, {"name": "Suppressed Brewer", "category": "coffee", "price": 80}
                    )
            assert (await karu_search.query(_Product, "suppressed").get()).total == 0
    finally:
        await app.close()


@pytest.mark.parametrize("queue_name", ["", "search-restore"])
async def test_search_soft_delete_and_restore_auto_sync(tmp_path: Path, queue_name: str) -> None:
    import dataclasses

    db_path = tmp_path / f"search_soft_{queue_name or 'direct'}.db"
    mem_queue = MemoryDriver()
    env_overrides: dict[str, str] = {
        "DB_URL": f"sqlite+aiosqlite:///{db_path}",
        "QUEUE_DRIVER": "memory",
        "SEARCH_DRIVER": "memory",
    }
    app = App(
        Options(
            env=read_testing_env(env_overrides),
            configure=(
                (
                    lambda cfg, _: dataclasses.replace(
                        cfg, search=dataclasses.replace(cfg.search, queue=queue_name)
                    )
                )
                if queue_name
                else None
            ),
            queue_connections={"memory": mem_queue},
            migrations=(Migration("001_soft_products", up=_soft_products_up),),
            searchable_models=(_SoftProduct,),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()

            async def _drain() -> None:
                if queue_name:
                    worker = Worker(
                        app.queue, queues=(queue_name,), stop_when_empty=True, log_jobs=False
                    )
                    await worker.run()

            item = await _create(_SoftProduct, {"name": "Restorable Dripper"})
            await _drain()
            assert (await karu_search.query(_SoftProduct, "dripper").get()).total == 1

            await _delete(item)
            await _drain()
            assert (await karu_search.query(_SoftProduct, "dripper").get()).total == 0

            item.deleted_at = None
            await _save(item)
            await _drain()
            assert (await karu_search.query(_SoftProduct, "dripper").get()).total == 1
    finally:
        await app.close()
