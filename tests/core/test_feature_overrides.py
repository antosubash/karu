"""One value of a flag for every check, whatever is defined or stored."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest

from karu import App, Options, feature
from karu.config import read_testing_env
from karu.feature import DatabaseFeatureStore, Rollout, Visitor, features_migration
from karu.testing import FeatureFake, record_queries

FLAGS = {"search": True, "redesign": Rollout(50), "tier": lambda user: f"tier-{user}"}
EVERYONE = (None, 1, "ada", Visitor("v1"))


class _OwnStore(DatabaseFeatureStore):
    """A store of an app, which can only read one value at a time."""

    get_many: Any = None


@pytest.fixture(params=["memory", "database", "one by one"])
async def app(request: pytest.FixtureRequest) -> AsyncGenerator[App]:
    store = "memory" if request.param == "memory" else "database"
    env = read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:", "FEATURE_STORE": store})
    own = _OwnStore if request.param == "one by one" else None
    options = Options(
        env=env, features=FLAGS, feature_store=own, migrations=(features_migration(),)
    )
    async with App(options) as app:
        await app.migrator().run()
        yield app


async def _value(app: App, name: str, scope: Any = None) -> Any:
    async with app.scope():  # a new one, which remembers no earlier answer
        return await feature.value(name, scope=scope)


@pytest.mark.parametrize("name", ["search", "redesign", "tier"])
async def test_an_override_wins_until_it_is_cleared(app: App, name: str) -> None:
    before = [await _value(app, name, scope) for scope in EVERYONE]
    for value in (False, True, "plan"):
        async with app.scope():
            await feature.value(name)
            await feature.override(name, value)
            assert await feature.value(name) == value  # also in the scope that asked before
        assert [await _value(app, name, scope) for scope in EVERYONE] == [value] * 4
        assert await _value(app, name, "new") == value
    async with app.scope():
        await feature.clear_override(name)
        await feature.clear_override(name)
    assert [await _value(app, name, scope) for scope in EVERYONE] == before


async def test_an_override_and_stored_values_leave_each_other_alone(app: App) -> None:
    async with app.scope():
        await feature.activate("tier", scope=1, value="pro")
        await feature.override("tier", False)
        await feature.activate("tier", scope=2, value="team")
        assert await feature.value("tier", scope=2) is False
        assert await feature.for_everyone().activate("tier", "free") == 2
        assert await feature.value("tier", scope=2) is False
        assert await feature.for_everyone().forget("tier") == 2
        await feature.activate("tier", scope=1, value="pro")
        assert await feature.overrides() == {"tier": False}
        assert await app.features.stored_names() == ["tier"]
        await feature.clear_override("tier")
        assert await feature.value("tier", scope=1) == "pro"
        assert await feature.overrides() == {}


async def test_purging_everything_removes_overrides(app: App) -> None:
    async with app.scope():
        await feature.override("search", False)
        await feature.purge()
        assert await feature.active("search")
        await feature.override("search", False)
        await feature.purge(["search"])
        assert await feature.active("search")


async def test_only_a_flag_of_the_app_can_be_overridden(app: App) -> None:
    async with app.scope():
        with pytest.raises(ValueError, match="no such feature flag"):
            await feature.override("serach", False)


async def test_an_override_wins_over_a_check_that_was_under_way(app: App) -> None:
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow(_scope: Any) -> bool:
        asked.set()
        await answer.wait()
        return True

    app.features.define("slow", slow)
    async with app.scope():
        check = asyncio.create_task(feature.active("slow", scope=1))
        await asked.wait()
        await feature.override("slow", False)
        answer.set()
        assert not await check
        assert not await feature.active("slow", scope=1)


async def test_the_name_of_the_overrides_is_taken(app: App) -> None:
    async with app.scope():
        with pytest.raises(ValueError, match="Karu uses itself"):
            await feature.activate("__overrides__")


async def test_the_fake_has_overrides(app: App) -> None:
    async with app.scope():
        with FeatureFake(app) as fake:
            fake.activate("tier", scope=1, value="pro").override("tier", False)
            fake.assert_inactive("tier", scope=1)
            assert await feature.value("tier", scope=1) is False
            fake.clear_override("tier").assert_active("tier", scope=1)
            assert await feature.value("tier", scope=1) == "pro"
            with pytest.raises(ValueError, match="no such feature flag"):
                fake.override("serach", False)


async def test_a_check_costs_one_read() -> None:
    env = read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:", "FEATURE_STORE": "database"})
    options = Options(env=env, features=FLAGS, migrations=(features_migration(),))
    async with App(options) as app:
        await app.migrator().run()
        with record_queries(app) as queries:
            assert await _value(app, "redesign", 1) in (True, False)
        assert len(queries) == 1
