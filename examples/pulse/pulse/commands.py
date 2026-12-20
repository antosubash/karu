"""Console commands (``python main.py pulse:...``)."""

from __future__ import annotations

from karu import date, db
from karu.console import ConsoleContext
from pulse.keys import issue_key
from pulse.settings import PulseSettings
from pulse.ticks import rollup_work

__all__ = ["CreateKeyCommand", "PruneCommand", "RollupCommand"]


def flag_value(args: tuple[str, ...], name: str, default: str | None = None) -> str | None:
    """``--name=value`` / ``--name value`` parser (karu only ships a private one)."""
    for idx, arg in enumerate(args):
        if arg == name and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(f"{name}="):
            return arg.split("=", 1)[1]
    return default


class RollupCommand:
    name = "pulse:rollup"
    description = (
        "Recompute minute rollups for the last N minutes (default 60) and run alert rules."
    )
    usage = "pulse:rollup [--minutes=60]"

    async def handle(self, c: ConsoleContext) -> int:
        minutes = int(flag_value(c.args, "--minutes", "60") or "60")
        async with c.app.scope():
            count = await rollup_work(minutes)
        c.info(f"recomputed {count} bucket(s)")
        return 0


class CreateKeyCommand:
    name = "pulse:create-key"
    description = "Create an ingest API key and print it once."
    usage = "pulse:create-key --name=<name> [--rate=600]"

    async def handle(self, c: ConsoleContext) -> int:
        name = flag_value(c.args, "--name")
        if not name:
            c.error("--name is required")
            return 1
        async with c.app.scope():
            default = c.app.services_of(PulseSettings).default_rate_limit
            rate = int(flag_value(c.args, "--rate", str(default)) or default)
            row, plain = await issue_key(name, rate)
        c.echo(plain)
        c.info(f"key #{row.id} created ({name}, {rate}/window)")
        return 0


class PruneCommand:
    name = "pulse:prune"
    description = "Delete raw events and samples older than the retention window."
    usage = "pulse:prune"

    async def handle(self, c: ConsoleContext) -> int:
        async with c.app.scope():
            days = c.app.services_of(PulseSettings).retention_days
            cutoff = date.add_days(date.now(), -days)
            events = await db.table("events").where("ts", "<", cutoff).delete()
            samples = await db.table("event_samples").where("created_at", "<", cutoff).delete()
        c.info(f"pruned {events} event(s), {samples} sample(s)")
        return 0
