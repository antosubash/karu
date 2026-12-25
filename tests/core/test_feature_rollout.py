"""Percentage rollouts of feature flags."""

from __future__ import annotations

import logging

import pytest

from karu import App, Options
from karu.config.env import read_testing_env
from karu.feature import MemoryFeatureStore, Rollout


async def test_a_rollout_is_stable_grows_and_stores_nothing() -> None:
    store = MemoryFeatureStore()
    app = App(Options(env=read_testing_env({}), feature_store=store))
    async with app.scope():
        app.features.define("new", Rollout(20))
        on = {i for i in range(1000) if await app.features.active("new", scope=i)}
        assert 150 < len(on) < 250
        app.features.define("new", Rollout(60), overwrite=True)
        more = {i for i in range(1000) if await app.features.active("new", scope=i)}
        assert on < more
        assert await store.stored_names() == []
        off = next(i for i in range(1000) if i not in more)
        await app.features.activate("new", scope=off)
        assert await app.features.active("new", scope=off)


async def test_a_rollout_without_a_scope_warns(caplog: pytest.LogCaptureFixture) -> None:
    app = App(Options(env=read_testing_env({}), features={"new": Rollout(50)}))
    with caplog.at_level(logging.WARNING, "karu.feature"):
        async with app.scope():
            assert not await app.features.active("new")
    assert "rollout_without_scope" in caplog.text


def test_a_rollout_inside_a_resolver_needs_a_salt() -> None:
    with pytest.raises(TypeError, match="salt"):
        Rollout(10)(1)


@pytest.mark.parametrize("percent", [-1, 101, True])
def test_a_rollout_needs_a_percentage(percent: float) -> None:
    with pytest.raises(ValueError, match="0 to 100"):
        Rollout(percent)
