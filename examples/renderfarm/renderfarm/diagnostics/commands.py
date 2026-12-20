"""Diagnostic console commands: ``renderfarm:probe`` and the ``--isolated`` ``renderfarm:sweep``."""

from __future__ import annotations

import asyncio

from karu import db
from karu.console._args import flag_value
from karu.console.command import ConsoleContext
from renderfarm.diagnostics.jobs import PROBES, record
from renderfarm.models.render import STATUS_RUNNING
from renderfarm.services import finalize


class ProbeCommand:
    """Dispatch N diagnostic jobs: ``renderfarm:probe --kind=unique --key=k --count=5``."""

    name = "renderfarm:probe"
    description = "Dispatch diagnostic queue jobs (record, unique, overlap, rate, fail, slow)."
    usage = "renderfarm:probe --kind=<kind> --key=<key> [--count=1] [--ms=0] [--connection=<name>]"

    async def handle(self, c: ConsoleContext) -> int:
        kind = flag_value(c.args, "--kind", "record") or "record"
        cls = PROBES.get(kind)
        if cls is None:
            c.error(f"Unknown probe kind {kind!r}; choose from {', '.join(PROBES)}.")
            return 1
        key = flag_value(c.args, "--key", "k") or "k"
        count = int(flag_value(c.args, "--count", "1") or 1)
        millis = flag_value(c.args, "--ms")
        connection = flag_value(c.args, "--connection")
        pushed = 0
        for index in range(count):
            kwargs: dict[str, object] = {"key": key if kind == "unique" else f"{key}-{index}"}
            if millis is not None and "ms" in cls.__dataclass_fields__:
                kwargs["ms"] = int(millis)
            envelope = await c.app.queue.dispatch(cls(**kwargs), connection=connection)
            pushed += 1 if envelope is not None else 0
        c.info(f"dispatched={count} enqueued={pushed}")
        return 0


class SweepCommand:
    """Maintenance sweep; ``--isolated`` makes concurrent invocations mutually exclusive."""

    name = "renderfarm:sweep"
    description = "Re-check running renders whose frames have all settled (hold with --hold=<s>)."
    usage = "renderfarm:sweep [--hold=0] [--isolated[=<exit code>]]"

    def isolation_lock_name(self, c: ConsoleContext) -> str:
        return "renderfarm:sweep"

    def isolation_expires_after(self) -> float:
        return 120.0

    async def handle(self, c: ConsoleContext) -> int:
        hold = float(flag_value(c.args, "--hold", "0") or 0)
        await record("sweep-start", "sweep")
        rows = await db.table("renders").where("status", STATUS_RUNNING).pluck("id")
        outcomes = [await finalize.try_finalize(int(rid)) for rid in rows]
        if hold:
            await asyncio.sleep(hold)
        await record("sweep-end", "sweep")
        c.info(f"swept {len(rows)} running render(s): {outcomes}")
        return 0
