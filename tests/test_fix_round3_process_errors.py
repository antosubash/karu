"""NEW-7: process timeout / pool errors name the command and the pool step."""

from __future__ import annotations

import pytest

from karu import process


async def test_timeout_error_names_command() -> None:
    with pytest.raises(process.ProcessTimeoutError, match=r"timeout of 0.2s.*sleep 30\.7"):
        await process.timeout(0.2).run(["sleep", "30.7"])


async def test_pool_timeout_names_step_key_and_command() -> None:
    with pytest.raises(process.ProcessTimeoutError) as ei:
        await process.pool(
            lambda p: (
                p.command(["echo", "hi"], name="fast"),
                p.command(["sleep", "30.8"], name="slow", proc=process.timeout(0.2)),
            )
        )
    msg = str(ei.value)
    assert "'slow'" in msg and "sleep 30.8" in msg and ei.value.step == "slow"


def test_unique_job_with_memory_cache_on_shared_queue_fails_at_boot() -> None:
    from karu import App, Options, StartupError
    from karu.config import Env, read_testing_env
    from karu.queue import job

    @job(name="r3.uniq", unique=True)
    class Uniq:
        async def handle(self) -> None: ...

    base = read_testing_env().as_dict()
    env = Env({**base, "QUEUE_DRIVER": "redis", "REDIS_URL": "redis://127.0.0.1:6379/11",
               "CACHE_DRIVER": "memory"})  # fmt: skip
    with pytest.raises(StartupError, match=r"r3\.uniq.*shared cache"):
        App(Options(env=env, jobs=(Uniq,)))
    # a shared cache, or a non-shared queue, boots fine
    App(
        Options(env=Env({**base, "QUEUE_DRIVER": "memory", "CACHE_DRIVER": "memory"}), jobs=(Uniq,))
    )
