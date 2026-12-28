"""Unit, contract, runtime integration, fake, and CLI tests for karu.settings."""

from __future__ import annotations

from typing import assert_type

import pytest

from karu import App, Options, Registrar, StartupError, db, settings
from karu.config import read_testing_env
from karu.mail import Email
from karu.settings import (
    DatabaseSettingsStore,
    MemorySettingsStore,
    Setting,
    parse_setting_input,
    settings_migration,
)
from karu.testing import TestClient
from karu.testing.contracts import contract_settings_store


def test_setting_definition_and_input_parsing() -> None:
    s_str = Setting(key="site.tagline", default="Hello", choices=("Hello", "World"))
    assert s_str.kind == "str"
    assert s_str.group == "site"
    assert s_str.label == "Tagline"
    assert parse_setting_input(s_str, "World") == "World"
    with pytest.raises(ValueError, match="must be one of"):
        parse_setting_input(s_str, "Other")

    s_bool = Setting(key="maintenance", default=False)
    assert s_bool.kind == "bool"
    assert s_bool.group == "general"
    assert parse_setting_input(s_bool, "true") is True
    assert parse_setting_input(s_bool, "off") is False
    with pytest.raises(ValueError, match="expects true/false"):
        parse_setting_input(s_bool, "maybe")

    s_int = Setting(key="billing.trial_days", default=14)
    assert s_int.kind == "int"
    assert parse_setting_input(s_int, "30") == 30
    with pytest.raises(ValueError, match="expects an integer"):
        parse_setting_input(s_int, "abc")

    s_float = Setting(key="ai.temperature", default=0.5)
    assert s_float.kind == "float"
    assert parse_setting_input(s_float, "1.25") == 1.25
    with pytest.raises(ValueError, match="must be a finite number"):
        parse_setting_input(s_float, "nan")

    with pytest.raises(ValueError, match="Invalid setting key"):
        Setting(key="bad..key", default="x")
    with pytest.raises(TypeError, match="default must be"):
        Setting(key="bad.type", default=["a"])  # type: ignore[arg-type]


async def test_memory_settings_store_contract() -> None:
    await contract_settings_store(MemorySettingsStore())


async def test_database_settings_store_contract() -> None:
    app = App(
        Options(
            env=read_testing_env({"SETTINGS_STORE": "database"}),
            migrations=(settings_migration(),),
        )
    )
    async with app, app.scope():
        await app.migrator().run()
        await contract_settings_store(DatabaseSettingsStore(app))


async def test_settings_manager_non_sticky_reads_and_tx_rollback() -> None:
    app = App(
        Options(
            env=read_testing_env({"SETTINGS_STORE": "database"}),
            migrations=(settings_migration(),),
            settings=(Setting(key="billing.trial_days", default=14),),
        )
    )
    async with app, app.scope():
        await app.migrator().run()

        # Reading a default must not persist it to the store
        assert await settings.get("billing.trial_days") == 14
        assert await settings.overrides() == {}

        # Setting a value persists and updates memo
        assert await settings.set("billing.trial_days", 30) == 30
        assert await settings.get("billing.trial_days") == 30
        assert await settings.overrides() == {"billing.trial_days": 30}

        # Transaction rollback flushes the UnitScope memo
        with pytest.raises(RuntimeError, match="boom"):
            async with db.transaction():
                await settings.set("billing.trial_days", 99)
                assert await settings.get("billing.trial_days") == 99
                raise RuntimeError("boom")
        assert await settings.get("billing.trial_days") == 30

        # Unknown keys raise KeyError and caller-supplied defaults are not memoized
        with pytest.raises(KeyError, match="Unknown setting"):
            await settings.get("does.not.exist")
        assert await settings.get("does.not.exist", default="a") == "a"
        assert await settings.get("does.not.exist", default="b") == "b"
        with pytest.raises(KeyError, match="Unknown setting"):
            await settings.get("does.not.exist")

        # Resetting restores the default
        await settings.reset("billing.trial_days")
        assert await settings.get("billing.trial_days") == 14
        assert await settings.overrides() == {}


async def test_settings_snapshot_cache_and_ttl_expiry() -> None:
    app = App(
        Options(
            env=read_testing_env({"SETTINGS_STORE": "database"}),
            migrations=(settings_migration(),),
            settings=(Setting(key="site.tagline", default="Hello"),),
        )
    )
    async with TestClient(app) as client:
        async with app.scope():
            await app.migrator().run()
            # First read warms the per-App snapshot
            assert await settings.get("site.tagline") == "Hello"

        # Out-of-band DB write (simulating another worker) is hidden until TTL expires
        external_store = DatabaseSettingsStore(app)
        async with app.scope():
            await external_store.set("site.tagline", "From Worker 2")
        async with app.scope():
            assert await settings.get("site.tagline") == "Hello"

        # Advancing the clock past the 5s TTL refreshes the snapshot automatically
        from datetime import timedelta

        client.travel(timedelta(seconds=6))
        async with app.scope():
            assert await settings.get("site.tagline") == "From Worker 2"

        # Writing inside a DB transaction without a UnitScope still invalidates snapshot on commit
        async with app.db.transaction():
            await app.settings.set("site.tagline", "From Tx")
        async with app.scope():
            assert await settings.get("site.tagline") == "From Tx"


async def test_package_and_options_setting_registration_and_validation() -> None:
    class BillingPackage:
        def register(self, r: Registrar) -> None:
            r.setting(Setting(key="billing.currency", default="USD", choices=("USD", "EUR")))

    app = App(
        Options(
            env=read_testing_env(),
            packages=(BillingPackage(),),
            settings=(Setting(key="billing.currency", default="EUR", choices=("USD", "EUR")),),
        )
    )
    async with app, app.scope():
        # App options override package default
        assert await settings.get("billing.currency") == "EUR"
        with pytest.raises(ValueError, match="must be one of"):
            await settings.set("billing.currency", "GBP")

    # Unsupported SETTINGS_STORE fails fast at boot
    with pytest.raises(StartupError, match="Unsupported SETTINGS_STORE"):
        App(Options(env=read_testing_env({"SETTINGS_STORE": "redis"})))


async def test_settings_fake_records_and_isolates_overrides() -> None:
    app = App(
        Options(
            env=read_testing_env(),
            settings=(Setting(key="site.banner", default="Welcome"),),
        )
    )
    async with TestClient(app) as client:
        with client.settings() as fake:
            fake.set("site.banner", "Maintenance soon")
            fake.assert_value("site.banner", "Maintenance soon")
            async with app.scope():
                assert await settings.get("site.banner") == "Maintenance soon"
            fake.assert_read("site.banner", times=1)
            fake.reset("site.banner")
            fake.assert_value("site.banner", "Welcome")

        # Outside the fake, the real manager still has the default
        async with app.scope():
            assert await settings.get("site.banner") == "Welcome"


async def test_runtime_mail_settings_apply_without_restart() -> None:
    app = App(Options(env=read_testing_env()))
    async with TestClient(app) as client:
        with client.fake_mail() as mailer:
            async with app.scope():
                before = await app.mail.send(
                    Email().subject("Before").text("hi").to("u@example.com")
                )
                await settings.set("mail.from_address", "support@acme.test")
                await settings.set("mail.from_name", "Acme Support")
                after = await app.mail.send(Email().subject("After").text("hi").to("u@example.com"))

        assert len(mailer.sent()) == 2
        assert before.from_address.email == "noreply@example.com"
        assert after.from_address.email == "support@acme.test"
        assert after.from_address.name == "Acme Support"


async def test_settings_cli_commands() -> None:
    app = App(
        Options(
            env=read_testing_env({"SETTINGS_STORE": "database"}),
            migrations=(settings_migration(),),
            settings=(Setting(key="site.tagline", default="Hello"),),
        )
    )
    async with TestClient(app) as client:
        async with app.scope():
            await app.migrator().run()

        listed = await client.command().run("settings:list")
        listed.assert_success()
        assert "site.tagline" in listed.output

        updated = await client.command().run("settings:set", "site.tagline", "New tagline")
        updated.assert_success()
        async with app.scope():
            assert await settings.get("site.tagline") == "New tagline"

        reset = await client.command().run("settings:reset", "site.tagline")
        reset.assert_success()
        async with app.scope():
            assert await settings.get("site.tagline") == "Hello"

        bad = await client.command().run("settings:set", "bad..key", "x")
        assert bad.exit_code == 1
        assert "Invalid setting key" in bad.output

    # Memory store refuses CLI writes with a helpful error
    mem_app = App(Options(env=read_testing_env({"SETTINGS_STORE": "memory"})))
    async with TestClient(mem_app) as client:
        res = await client.command().run("settings:set", "app.name", "Oops")
        assert res.exit_code == 1
        assert "SETTINGS_STORE=database" in res.output


async def test_typed_setting_objects_on_manager_facade_and_fake() -> None:
    trial = Setting(key="billing.trial_days", default=14)
    theme = Setting(key="site.theme", default="light", choices=("light", "dark"))
    unregistered = Setting(key="billing.grace_days", default=3)

    app = App(
        Options(
            env=read_testing_env(),
            settings=(trial, theme),
        )
    )
    async with TestClient(app) as client:
        async with app.scope():
            days = await settings.get(trial)
            assert_type(days, int)
            assert days == 14

            updated = await settings.set(trial, 30)
            assert_type(updated, int)
            assert updated == 30
            assert_type(await settings.get(trial), int)
            assert await settings.get(trial) == 30

            cached_days = app.settings.cached(trial)
            assert_type(cached_days, int)
            assert cached_days == 30

            assert app.settings.definition(trial) == trial
            app.settings.drop_memo(trial)

            await settings.reset(trial)
            assert await settings.get(trial) == 14

            current_theme = await app.settings.get(theme)
            assert_type(current_theme, str)
            assert current_theme == "light"
            new_theme = await app.settings.set(theme, "dark")
            assert_type(new_theme, str)
            assert new_theme == "dark"
            await app.settings.reset(theme)
            assert await app.settings.get(theme) == "light"

            # Unregistered Setting[T] still respects registration and optional fallback default
            with pytest.raises(KeyError, match="Unknown setting"):
                await settings.get(unregistered)
            fallback = await settings.get(unregistered, default=7)
            assert_type(fallback, int)
            assert fallback == 7
            with pytest.raises(KeyError, match="defines no such setting"):
                await settings.set(unregistered, 5)
            with pytest.raises(KeyError, match="defines no such setting"):
                await settings.reset(unregistered)

        # SettingsFake accepts Setting[T] on set, reset, assert_read, and assert_value
        with client.settings() as fake:
            fake.set(trial, 45)
            fake.assert_value(trial, 45)
            async with app.scope():
                assert await settings.get(trial) == 45
            fake.assert_read(trial, times=1)
            fake.reset(trial)
            fake.assert_value(trial, 14)
