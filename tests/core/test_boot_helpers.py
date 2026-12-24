"""Shared startup helpers: driver names, Redis connections, hook arguments and probes."""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Any

import pytest
from rich.console import Console as RichConsole

from karu import App, Options
from karu._internal.callables import call_with_accepted
from karu._internal.json import SecretStr
from karu._internal.redis_config import configured_urls, connection_for
from karu.config.env import read_testing_env
from karu.config.models import (
    AIConfig,
    BroadcastConfig,
    CacheConfig,
    Config,
    FeaturesConfig,
    HashingConfig,
    QueueConfig,
    RedisConfig,
    SearchConfig,
    SessionConfig,
    WorkflowConfig,
)
from karu.console import Console
from karu.console._serve import url_host
from karu.testing import HttpFake, TestClient


@pytest.mark.parametrize(
    ("build", "attribute", "expected"),
    [
        (lambda: CacheConfig(driver=" Redis "), "driver", "redis"),
        (lambda: SessionConfig(driver=" Redis "), "driver", "redis"),
        (lambda: QueueConfig(driver=" Redis "), "driver", "redis"),
        (lambda: SearchConfig(driver=" Database "), "driver", "database"),
        (lambda: BroadcastConfig(driver=" Redis "), "driver", "redis"),
        (lambda: HashingConfig(driver=" BCrypt "), "driver", "bcrypt"),
        (lambda: FeaturesConfig(store=" Database "), "store", "database"),
        (lambda: WorkflowConfig(store=" Memory "), "store", "memory"),
        (lambda: AIConfig(conversation_store=" Memory "), "conversation_store", "memory"),
    ],
)
def test_driver_names_ignore_case_and_spaces(
    build: Callable[[], Any], attribute: str, expected: str
) -> None:
    assert getattr(build(), attribute) == expected


def test_redis_urls_come_from_the_environment_and_the_options() -> None:
    config = Config(
        redis=RedisConfig(url=SecretStr("redis://env/0")),
        cache=CacheConfig(url=SecretStr("redis://env/1")),
    )
    assert configured_urls(Options(), Config()) == {}
    assert configured_urls(Options(redis_urls={"cache": "redis://own/2"}), config) == {
        "default": "redis://env/0",
        "cache": "redis://own/2",
    }


def test_a_service_uses_its_own_redis_connection_before_the_default_one() -> None:
    assert connection_for("queue", ("default", "queue")) == "queue"
    assert connection_for("queue", ("default", "cache")) == "default"
    with pytest.raises(ValueError, match="QUEUE_DRIVER is 'redis' but no Redis connection"):
        connection_for("queue", ("cache",))
    with pytest.raises(ValueError, match=r"CACHE_DRIVER is 'redis'.*CACHE_URL or REDIS_URL"):
        connection_for("cache", ())


def test_hooks_get_only_the_arguments_they_ask_for() -> None:
    assert call_with_accepted(lambda: (), 1, 2) == ()
    assert call_with_accepted(lambda a: (a,), 1, 2) == (1,)
    assert call_with_accepted(lambda a, b=0: (a, b), 1, 2) == (1, 2)
    assert call_with_accepted(lambda *args: args, 1, 2) == (1, 2)
    assert call_with_accepted(lambda a, *, flag=False: (a, flag), 1, 2) == (1, False)


def test_an_ipv6_host_goes_in_brackets_in_a_url() -> None:
    assert [url_host(h) for h in ("::1", "[::1]", "127.0.0.1")] == ["[::1]", "[::1]", "127.0.0.1"]


async def test_probes_answer_get_and_head_only() -> None:
    async with TestClient(Options()) as client:
        path = client.app.options.routes.health
        assert path
        (await client.get(path)).assert_ok()
        (await client.head(path)).assert_ok()
        assert (await client.post(path)).status_code != 200


async def test_a_command_for_a_missing_service_ends_with_an_error() -> None:
    class NeedsCache:
        name = "needs:cache"
        description = "Uses a service the app does not have."

        async def handle(self, c: Any) -> int:
            c.require_service("nothing", "Nothing manager")
            return 0

    out = io.StringIO()
    app = App(Options(env=read_testing_env()))
    console = Console(app, (NeedsCache(),), console=RichConsole(file=out, width=100))
    assert await console.arun(["needs:cache"]) == 1
    assert "Nothing manager is not configured on this app." in out.getvalue()


def test_a_fake_sequence_needs_an_answer() -> None:
    with pytest.raises(ValueError, match="at least one"):
        HttpFake().sequence([])
