"""Built-in console command for running registered database seeders."""

from __future__ import annotations

from karu.console._args import flag_value, has_flag
from karu.console.command import ConsoleContext

__all__ = ["DbSeedCommand"]


class DbSeedCommand:
    """Run all registered database seeders or a single named seeder."""

    name = "db:seed"
    description = "Run registered database seeders."
    usage = "db:seed [--seeder=<name>] [--mute-events] [--force]"
    accepted_options = ("mute-events", "force")
    value_options = ("seeder", "class")

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("db:seed requires an application instance.")
            return 1
        if has_flag(c.args, "--force"):
            c.force = True
        cfg_env = getattr(getattr(getattr(c.app, "config", None), "app", None), "env", None)
        if cfg_env is not None:
            c.env_name = str(cfg_env)
        if str(c.env_name).strip().lower() == "production" and not c.confirm_to_proceed(
            "Application is in production. Run database seeders?"
        ):
            return 1

        only = (
            flag_value(c.args, "--seeder")
            or flag_value(c.args, "--class")
            or c.options.get("seeder")
            or c.options.get("class")
        )
        mute_events = has_flag(c.args, "--mute-events") or bool(c.options.get("mute_events", False))
        try:
            ran = await c.app.seeder(mute_events=mute_events).run(only=only)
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
