"""Scope error messages name real helpers; ticks and the JSON encoder are public."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import karu
import karu.jsonlib
from karu import App, Options, ScopeError, require_app
from karu._internal.errors import KaruError
from karu.config.env import read_testing_env
from karu.crypt.encrypter import generate_key
from karu.model.relations import morph_alias_to_class
from karu.task.ticks import Tick


def _app(tmp_path: Path, ticks: list[Tick] | None = None) -> App:
    env = read_testing_env({"APP_KEY": generate_key(), "APP_ENV": "testing"}, root=tmp_path)
    return App(Options(env=env, ticks=ticks or []))


def test_require_app_outside_scope_names_helpers() -> None:
    with pytest.raises(ScopeError) as ei:
        require_app("thing")
    msg = str(ei.value)
    assert "async with app.scope()" in msg
    assert "db=" not in msg  # no generic `db=` advice; call sites add their own hint
    assert "client.scope()" in msg
    # Every helper named actually exists.
    assert callable(App.scope)
    assert callable(karu.require_app)


async def test_db_current_without_scope_and_without_db(tmp_path: Path) -> None:
    import karu.db as kdb

    with pytest.raises(ScopeError, match=r"async with app\.scope\(\)"):
        kdb.current()


def test_unknown_morph_alias_names_scope_and_morphs() -> None:
    with pytest.raises(ValueError) as ei:
        morph_alias_to_class("nope")
    msg = str(ei.value)
    assert "Options.morphs" in msg
    assert "app.scope()" in msg
    assert "morphs=" in msg


def test_redirect_route_and_via_messages() -> None:
    from karu.auth.via import set_current_user
    from karu.web.redirect import redirect_route

    with pytest.raises(ScopeError, match=r"app\.scope\(\)"):
        set_current_user(None)
    with pytest.raises(RuntimeError, match=r"app\.scope\(\)"):
        redirect_route("x")


async def test_inertia_helper_message() -> None:
    from karu.inertia import flash

    with pytest.raises(KaruError, match=r"request=request"):
        flash("k", "v")


def test_app_ticks_public(tmp_path: Path) -> None:
    async def fn() -> None:
        return None

    t = Tick(name="beat", interval=5.0, fn=fn)
    app = _app(tmp_path, [t])
    assert app.ticks == (t,)
    assert _app(tmp_path).ticks == ()


def test_public_json_encoder() -> None:
    payload = {
        "d": Decimal("1.50"),
        "t": datetime(2026, 1, 2, tzinfo=UTC),
        "day": date(2026, 1, 2),
    }
    out = karu.jsonlib.dumps(payload)
    assert '"d":"1.50"' in out
    assert '"day":"2026-01-02"' in out
    assert karu.jsonlib.loads(out)["day"] == "2026-01-02"
    assert isinstance(karu.jsonlib.dumps_bytes(payload), bytes)
    assert karu.jsonlib.html_safe_json_dumps({"x": "</script>"}).count("</script>") == 0
