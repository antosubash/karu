"""Built-in console command for running registered database seeders."""

from __future__ import annotations

import click

from karu.console._click import ValueOption
from karu.console.command import ConsoleContext

__all__ = ["DbSeedCommand"]


class DbSeedCommand:
    """Run all registered database seeders or a single named seeder."""

    name = "db:seed"
    description = "Run registered database seeders."
    params = (
        ValueOption(["--seeder", "--class", "seeder"], help="Run only this seeder."),
        click.Option(["--mute-events"], is_flag=True, help="Don't dispatch model events."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("db:seed requires an application instance.")
            return 1
        cfg_env = getattr(getattr(getattr(c.app, "config", None), "app", None), "env", None)
        if cfg_env is not None:
            c.env_name = str(cfg_env)
        if str(c.env_name).strip().lower() == "production" and not c.confirm_to_proceed(
            "Application is in production. Run database seeders?"
        ):
            return 1

        try:
            ran = await c.app.seeder(mute_events=c.params["mute_events"]).run(
                only=c.params["seeder"]
            )
        except KeyError as exc:
            message = str(exc.args[0]) if exc.args else str(exc)
            known = ", ".join(str(getattr(s, "name", s)) for s in c.app.seeders) or "(none)"
            c.error(f"{message} Registered seeders: {known}")
            return 1
        if not ran:
            c.info("Nothing to seed.")
            return 0
        for name in ran:
            c.info(f"Seeded: {name}")
        return 0
