"""Round-3 regression tests: boot errors, CLI output, typing, schema, public import paths."""

from __future__ import annotations

import pickle
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Annotated, Any, assert_type

import pytest

import karu
from karu import App, Options, Package, Registrar, StartupError, model
from karu._internal.errors import ScopeError
from karu.cache.manager import CacheManager
from karu.config import Env, read_testing_env
from karu.console import flag_value, has_flag, positional_args
from karu.db import DB
from karu.factory import Factory
from karu.model.query import ModelQuery
from karu.schema import Blueprint
from karu.web import Request


def test_startup_error_accepts_message_exception_and_sequence() -> None:
    assert "boom" in str(StartupError("boom"))
    assert "bad" in str(StartupError(ValueError("bad")))
    err = StartupError([ValueError("a"), ValueError("b")])
    assert len(err.errors) == 2 and "(2 errors)" in str(err)
    assert "(1 error)" in str(StartupError("x"))


class _EnvPkg(Package):
    def register(self, r: Registrar) -> None:
        r.env.int_("PKG_LIMIT", 1)
        r.env.int_("PKG_LIMIT", 1)  # read twice
        r.env.require("PKG_NEEDED")


def test_package_env_errors_are_deduplicated_and_attributed() -> None:
    env = read_testing_env({"PKG_LIMIT": "abc"})
    with pytest.raises(StartupError) as ei:
        App(Options(env=env, packages=(_EnvPkg(),)))
    msg = str(ei.value)
    assert msg.count("PKG_LIMIT") == 1
    assert "Package _EnvPkg" in msg
    assert "PKG_NEEDED is required" in msg
    assert "(2 errors)" in msg


def test_env_get() -> None:
    env = read_testing_env({"X": "1"})
    assert env.get("X") == "1"
    assert env.get("NOPE") is None
    assert env.get("NOPE", "d") == "d"
    assert isinstance(env, Env)


def _run_main(
    tmp_path: Path, extra_env: dict[str, str] | None = None, *args: str
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "main.py"
    script.write_text(
        textwrap.dedent(
            """
            import karu
            from karu import Options, Package, Registrar
            from karu.config import read_testing_env

            class P(Package):
                def register(self, r: Registrar) -> None:
                    r.env.int_("BAD_ONE", 1)

            env = read_testing_env({"BAD_ONE": "x"})
            raise SystemExit(karu.run(Options(env=env, packages=(P(),))))
            """
        )
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, str(script), *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **(extra_env or {})},
        timeout=60,
        check=False,
    )


def test_cli_boot_error_is_clean_without_traceback(tmp_path: Path) -> None:
    r = _run_main(tmp_path, None, "list")
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    assert "BAD_ONE" in r.stderr and "Package P" in r.stderr
    verbose = _run_main(tmp_path, None, "list", "--traceback")
    assert "Traceback" in verbose.stderr
    envd = _run_main(tmp_path, {"KARU_TRACEBACK": "1"}, "list")
    assert "Traceback" in envd.stderr


def test_public_flag_parser() -> None:
    args = ("--name=x", "--out", "f", "pos", "--verbose")
    assert flag_value(args, "--name") == "x"
    assert flag_value(args, "--out") == "f"
    assert has_flag(args, "--verbose")
    assert positional_args(args, value_flags=["--out"]) == ["pos"]


def test_public_error_and_secret_paths() -> None:
    from karu.errors import HttpError, NotFoundError
    from karu.web import NotFoundError as WebNotFound

    assert NotFoundError is WebNotFound and issubclass(NotFoundError, HttpError)
    assert karu.errors.StartupError is StartupError
    from karu import SecretStr
    from karu._internal.json import SecretStr as Internal

    assert SecretStr is Internal
    from karu.testing import WebSocketClosed

    assert issubclass(WebSocketClosed, Exception)


def test_blueprint_primary_accepts_varargs_and_list() -> None:
    a, b = Blueprint("t"), Blueprint("t")
    a.primary("x", "y")
    b.primary(["x", "y"])
    assert a.primary_keys == b.primary_keys == ("x", "y")


def test_scope_error_hints_are_tailored() -> None:
    from karu import require_app
    from karu.event import dispatch

    with pytest.raises(ScopeError) as ei:
        require_app()
    assert "db=" not in str(ei.value) and "app.scope()" in str(ei.value)

    import asyncio

    with pytest.raises(ScopeError) as ei2:
        asyncio.run(dispatch(object()))
    assert "db=" not in str(ei2.value)

    @model.dataclass(kw_only=True, slots=True, table="r3_items")
    class Item(model.Model):
        id: Annotated[int | None, model.pk()] = None

    with pytest.raises(ScopeError) as ei3:
        model.query(Item)
    assert "model.query()" in str(ei3.value) and "pass `db=`" in str(ei3.value)

    with pytest.raises(ScopeError) as ei4:
        Factory.for_model(Item, lambda f: {}).make()
        asyncio.run(Factory.for_model(Item, lambda f: {}).create())
    assert "Factory.create()" in str(ei4.value) and "`db=`" in str(ei4.value)


# --- static typing (verified by `ty check`; assert_type is a no-op at runtime) ---------------


@model.dataclass(kw_only=True, slots=True, table="r3_typed")
class Typed(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str = ""


def _typing_probe(req: Request, app: App, q: ModelQuery[Typed], f: Factory[Typed]) -> None:
    assert_type(q.with_("x"), ModelQuery[Typed])
    assert_type(q.with_count("x").has("y"), ModelQuery[Typed])
    assert_type(req.app, App)
    assert_type(app.cache, CacheManager)
    assert_type(app.db, DB)
    assert_type(f.make(), Typed)
    assert_type(f.make_many(), list[Typed])


async def _typing_probe_async(f: Factory[Typed]) -> None:
    assert_type(await f.create(), Typed)
    assert_type(await f.create_many(), list[Typed])


def test_counted_make_is_deprecated_in_favour_of_make_many() -> None:
    from dataclasses import dataclass as _dc

    from karu.factory import Factory

    @_dc
    class _Row:
        title: str

    factory = Factory.for_model(_Row, lambda _f: {"title": "t"}).count(2)
    assert [r.title for r in factory.make_many()] == ["t", "t"]
    with pytest.warns(DeprecationWarning, match="make_many"):
        rows: object = factory.make()
    assert isinstance(rows, list) and len(rows) == 2


def test_startup_error_is_an_exception_group() -> None:
    def fail() -> None:
        try:
            raise KeyError("APP_KEY")
        except KeyError as exc:
            raise StartupError([ValueError("bad port"), exc]) from None

    caught: list[ExceptionGroup[Any]] = []
    try:
        fail()
    except* KeyError as group:
        caught.append(group)
    except* ValueError as group:
        caught.append(group)
    assert [type(g) for g in caught] == [StartupError, StartupError]
    assert "(1 error)" in str(caught[0]) and "APP_KEY" in str(caught[0])

    err = StartupError([ValueError("a"), ValueError("b")])
    assert err.errors is err.exceptions
    assert isinstance(err, karu.errors.KaruError)
    again = pickle.loads(pickle.dumps(err))  # noqa: S301
    assert type(again) is StartupError and str(again) == str(err)
