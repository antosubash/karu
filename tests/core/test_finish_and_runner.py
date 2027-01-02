"""Direct behavioral tests for ``karu.finish`` and ``karu.runner``."""

from __future__ import annotations

from pathlib import Path

import pytest

from karu import App, Options, run
from karu._internal.errors import ScopeError
from karu.config.env import Env
from karu.finish import on_finish, on_finish_for


async def test_on_finish_and_on_finish_for_lifecycle() -> None:
    events: list[str] = []
    app = App(Options(env=Env({})))
    try:
        async with app.scope():
            on_finish(lambda: events.append("first"))
            on_finish_for("k", lambda: events.append("replaced-old"))
            on_finish_for("k", lambda: events.append("replaced-new"))
            assert events == []
        assert events == ["first", "replaced-new"]
    finally:
        await app.close()


async def test_on_finish_errors_outside_scope_and_when_disabled() -> None:
    with pytest.raises(ScopeError):
        on_finish(lambda: None)

    with pytest.raises(ScopeError):
        on_finish_for("key", lambda: None)

    app = App(Options(env=Env({})))
    try:
        async with app.scope(with_finish=False):
            with pytest.raises(RuntimeError, match="finish support enabled"):
                on_finish(lambda: None)
            with pytest.raises(RuntimeError, match="finish support enabled"):
                on_finish_for("key", lambda: None)
    finally:
        await app.close()


def test_runner_executes_command_and_returns_zero() -> None:
    code = run(Options(env=Env({})), argv=["info"])
    assert code == 0


def test_runner_startup_error_default_and_traceback_modes(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _bad_configure(cfg: object, env: object) -> None:
        raise ValueError("broken boot config")

    # Default mode: clean formatted message + hint, no traceback
    monkeypatch.delenv("KARU_TRACEBACK", raising=False)
    code = run(Options(env=Env({}), configure=_bad_configure), argv=["info"])
    assert code == 1
    captured = capsys.readouterr()
    assert "broken boot config" in captured.err
    assert "--traceback" in captured.err
    assert "Traceback (most recent call last):" not in captured.err

    # --traceback flag: prints full traceback
    code_flag = run(Options(env=Env({}), configure=_bad_configure), argv=["info", "--traceback"])
    assert code_flag == 1
    captured_flag = capsys.readouterr()
    assert "Traceback (most recent call last):" in captured_flag.err
    assert "broken boot config" in captured_flag.err

    # KARU_TRACEBACK=1 env var: prints full traceback
    monkeypatch.setenv("KARU_TRACEBACK", "1")
    code_env = run(Options(env=Env({}), configure=_bad_configure), argv=["info"])
    assert code_env == 1
    captured_env = capsys.readouterr()
    assert "Traceback (most recent call last):" in captured_env.err


def test_runner_standalone_commands_bypass_app_boot(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _bad_configure(cfg: object, env: object) -> None:
        raise ValueError("broken boot config")

    broken = Options(env=Env({}), configure=_bad_configure)

    # docs:search succeeds without booting App
    code_docs = run(broken, argv=["docs:search", "Env"])
    assert code_docs == 0
    out_docs = capsys.readouterr().out
    assert ".md:" in out_docs

    # docs:read succeeds without booting App
    code_read = run(broken, argv=["docs:read", "testing.md", "--section", "TestClient"])
    assert code_read == 0
    out_read = capsys.readouterr().out
    assert "TestClient" in out_read

    # key:generate --show succeeds without booting App
    code_show = run(broken, argv=["key:generate", "--show"])
    assert code_show == 0
    out_show = capsys.readouterr().out
    assert "base64:" in out_show

    # key:generate writes .env under Options.base_path without booting App
    code_write = run(
        Options(base_path=tmp_path, configure=_bad_configure),
        argv=["key:generate"],
    )
    assert code_write == 0
    capsys.readouterr()
    assert (tmp_path / ".env").is_file()
    assert "APP_KEY=base64:" in (tmp_path / ".env").read_text(encoding="utf-8")

    # --version succeeds without booting App
    code_ver = run(broken, argv=["--version"])
    assert code_ver == 0
    assert "karu " in capsys.readouterr().out
