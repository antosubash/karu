"""Built-in console command for running registered database seeders."""

from __future__ import annotations

from karu.console.command import ConsoleContext

__all__ = ["DbSeedCommand"]


def _flag_value(args: tuple[str, ...], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, arg in enumerate(args):
        if arg == flag and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


class DbSeedCommand:
    """Run all registered database seeders or a single named seeder."""

    name = "db:seed"
    description = "Run registered database seeders."

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("db:seed requires an application instance.")
            return 1
        if "--force" in c.args:
            c.force = True
        cfg_env = getattr(getattr(getattr(c.app, "config", None), "app", None), "env", None)
        if cfg_env is not None:
            c.env_name = str(cfg_env)
        if str(c.env_name).strip().lower() == "production" and not c.confirm_to_proceed(
            "Application is in production. Run database seeders?"
        ):
            return 1

        only = (
            _flag_value(c.args, "--seeder")
            or _flag_value(c.args, "--class")
            or c.options.get("seeder")
            or c.options.get("class")
        )
        mute_events = "--mute-events" in c.args or bool(c.options.get("mute_events", False))
        try:
            ran = await c.app.seeder(mute_events=mute_events).run(only=only)
        except KeyError as exc:
            c.error(str(exc))
            return 1
        if not ran:
            c.info("Nothing to seed.")
            return 0
        for name in ran:
            c.info(f"Seeded: {name}")
        return 0
