"""Boot wiring: packages, builder/services, fail-fast StartupError aggregation."""

from __future__ import annotations

import pytest
from relay_testkit import make_app, relay_env

from karu import App, Options, Registrar, StartupError, builder
from karu.config import Env
from karu.task import Tick
from relay.bootstrap import create_options
from relay.bridge import Bridge, BridgePackage
from relay.package import RelayPackage


def test_boot_registers_child_package_builder_service_and_tick() -> None:
    app = make_app()
    bridge = app.services_of(Bridge)
    assert bridge.settings is not None and bridge.settings.node_id == "node-test"
    names = {c.name for c in app.commands}
    assert {"relay:nodes", "relay:user", "relay:digest"} <= names
    ticks = [t for t in vars(app)["_ticks"] if isinstance(t, Tick)]  # no public accessor
    assert [t.name for t in ticks] == ["relay.bridge.supervisor"]
    assert {m.name for m in app.migrations} >= {"m20261201000000_create_users"}
    # The parent registered channel authorizers onto the same builder instance.
    assert len(bridge.hub._authorizers) == 2


def test_two_apps_get_isolated_bridges() -> None:
    a, b = make_app(), make_app({"RELAY_NODE_ID": "node-b"})
    assert a.services_of(Bridge) is not b.services_of(Bridge)
    assert b.services_of(Bridge).node_id == "node-b"


def test_misconfiguration_collects_every_error_into_one_startup_error() -> None:
    env = relay_env(
        {
            "RELAY_BRIDGE": "redis",  # but no REDIS_URL
            "RELAY_OUTBOX_SIZE": "lots",  # Env.int_ parse failure
            "RELAY_HEARTBEAT": "2s",
            "RELAY_PRESENCE_TTL": "1s",  # < 2x heartbeat
            "RELAY_PREFIX": "chat:",  # must be relay-namespaced (pub/sub is cross-DB)
            "APP_KEY": "",  # encrypt_wire needs a key
        }
    )
    with pytest.raises(StartupError) as info:
        App(create_options(env))
    text = "\n".join(str(e) for e in info.value.errors)
    assert "requires REDIS_URL" in text
    assert "Invalid integer for RELAY_OUTBOX_SIZE" in text
    assert "RELAY_PRESENCE_TTL" in text
    assert "RELAY_PREFIX" in text
    assert "requires APP_KEY" in text
    assert len(info.value.errors) == 5


def test_finding_env_errors_raised_inside_package_register_are_dropped() -> None:
    """FINDINGS #1 repro: Env getter errors from Package.register never reach StartupError."""

    class ReadsEnv:
        def register(self, r: Registrar) -> None:
            r.env.int_("WORKERS", 4)

    app = App(Options(env=Env({"WORKERS": "four"}), packages=(ReadsEnv(),)))
    assert app.env.errors  # the error was recorded...
    # ...but App() already drained env.errors before packages ran, so boot succeeded.


def test_builder_is_order_independent_between_parent_and_child() -> None:
    seen: list[Bridge] = []

    class Child:
        def register(self, r: Registrar) -> None:
            seen.append(builder(r, Bridge))

    class Parent:
        def register(self, r: Registrar) -> None:
            r.packages(Child(), BridgePackage())
            seen.append(builder(r, Bridge))

    app = App(create_options(relay_env()).__class__(env=relay_env(), packages=(Parent(),)))
    assert seen[0] is seen[1] is app.services_of(Bridge)


def test_relay_package_is_deduplicated() -> None:
    opts = create_options(relay_env())
    app = App(opts.__class__(env=opts.env, packages=(RelayPackage(), RelayPackage())))
    assert sum(1 for c in app.commands if c.name == "relay:nodes") == 1


async def test_finding_shutdown_hooks_run_unscoped_and_only_once() -> None:
    """FINDINGS #5 repro: on_shutdown has no UnitScope and is dropped after the first stop."""
    from karu import current_app

    calls: list[object] = []

    class Hooked:
        def register(self, r: Registrar) -> None:
            r.on_shutdown(lambda: calls.append(current_app()))

    app = App(Options(env=relay_env(), packages=(Hooked(),)))
    async with app:
        pass
    async with app:  # restarted App (e.g. a second TestClient) - hook is gone
        pass
    assert calls == [None]
