"""Round-5 DX regressions: encrypted SecretStr columns, bulk model writes, typed keys."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

import pydantic
import pytest

from karu import App, Options, model
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.config import DatabaseConfig
from karu.config.env import read_testing_env
from karu.crypt import Encrypted
from karu.crypt.encrypter import Encrypter, generate_key
from karu.db import DB, open_db
from karu.model.hydrate import dehydrate_insert, hydrate_row
from karu.schema import Blueprint, Schema

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


@model.dataclass(kw_only=True, table="r5_vaults")
class _Vault(model.Model):
    id: Annotated[int | None, model.pk()] = None
    secret: Annotated[SecretStr | None, model.encrypted()] = None
    py_secret: Annotated[pydantic.SecretStr | None, model.encrypted()] = None
    wrapped: Annotated[Encrypted[SecretStr] | None, model.encrypted()] = None
    plain: Annotated[str | None, model.encrypted()] = None


def _roundtrip(values: dict[str, object]) -> tuple[dict[str, object], _Vault]:
    enc = Encrypter(generate_key())
    spec = model.model_spec(_Vault)
    row = dehydrate_insert(values, spec, now=_NOW, encrypter=enc)
    return row, hydrate_row(_Vault, {"id": 1, **row}, encrypter=enc)


def test_secretstr_in_encrypted_column_round_trips_as_secretstr() -> None:
    row, vault = _roundtrip({"secret": SecretStr("whsec_123")})
    enc_text = str(row["secret"])
    assert enc_text.startswith("v1.")
    assert isinstance(vault.secret, SecretStr)
    assert vault.secret.get_secret_value() == "whsec_123"


def test_pydantic_secretstr_and_wrapped_secret_round_trip() -> None:
    _, vault = _roundtrip(
        {
            "py_secret": pydantic.SecretStr("p-1"),
            "wrapped": Encrypted(SecretStr("w-1")),
            "plain": SecretStr("plain-1"),
        }
    )
    assert isinstance(vault.py_secret, pydantic.SecretStr)
    assert vault.py_secret.get_secret_value() == "p-1"
    assert isinstance(vault.wrapped, Encrypted)
    assert isinstance(vault.wrapped.value, SecretStr)
    assert vault.wrapped.value.get_secret_value() == "w-1"
    # A plain ``str`` column stores the unwrapped secret, never the "**********" mask.
    assert vault.plain == "plain-1"


@pytest.mark.parametrize("bad", [42, 1.5, b"bytes", {"a": 1}, ["x"], Encrypted(7)])
def test_encrypted_column_refuses_non_string_values(bad: object) -> None:
    with pytest.raises(TypeError, match="encrypted"):
        _roundtrip({"plain": bad})


# ---------------------------------------------------------------------------
# feedwatch#9 / ledger#13: bulk ModelQuery writes; typed keys (clinic#11)
# ---------------------------------------------------------------------------


@model.dataclass(kw_only=True, table="r5_checks")
class _Check(model.Model):
    id: Annotated[int | None, model.pk()] = None
    host: str
    status: str = "ok"
    balance: Decimal = Decimal("0.00")
    note: Annotated[str | None, model.encrypted()] = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


@model.dataclass(kw_only=True, table="r5_plain")
class _Plain(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str


_CLOCK = FrozenClock()


async def _checks_app() -> tuple[App, DB]:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))

    def define(t: Blueprint) -> None:
        t.id()
        t.string("host", 40)
        t.string("status", 20)
        t.decimal("balance", 12, 2)
        t.text("note").nullable()
        t.timestamps_tz()
        t.soft_deletes_tz()

    await Schema(db).create("r5_checks", define)
    await Schema(db).create("r5_plain", lambda t: (t.id(), t.string("name", 20)))
    env = read_testing_env({"APP_KEY": generate_key()})
    app = App(Options(env=env, db=db))
    app.set_clock(_CLOCK)
    return app, db


async def test_model_query_bulk_update_maps_fields_and_touches_updated_at() -> None:
    app, db = await _checks_app()
    async with app.scope():
        _CLOCK.freeze(datetime(2026, 1, 1, tzinfo=UTC))
        a = await model.create(_Check, {"host": "a"})
        await model.create(_Check, {"host": "b"})
        _CLOCK.freeze(datetime(2026, 2, 1, tzinfo=UTC))
        n = (
            await model.query(_Check)
            .where("host", "a")
            .update({"status": "down", "note": "secret"})
        )
        assert n == 1
        fresh = await model.find_or_fail(_Check, model.key(a))
        assert fresh.status == "down"
        assert fresh.note == "secret"  # encrypted like single-model writes
        assert fresh.updated_at == datetime(2026, 2, 1, tzinfo=UTC)
        raw = await db.table("r5_checks").where("host", "a").value("note")
        assert raw != "secret"
        with pytest.raises(ValueError, match="nope"):
            await model.query(_Check).update({"nope": 1})
    await db.close()


async def test_model_query_bulk_delete_is_soft_and_force_delete_is_hard() -> None:
    app, db = await _checks_app()
    async with app.scope():
        for host in ("a", "b", "c"):
            await model.create(_Check, {"host": host})
        assert await model.query(_Check).where("host", "a").delete() == 1
        assert await model.query(_Check).count() == 2
        assert await db.table("r5_checks").count() == 3  # soft deleted
        assert await model.query(_Check).only_trashed().restore() == 1
        assert await model.query(_Check).count() == 3
        assert await model.query(_Check).where("host", "b").force_delete() == 1
        assert await db.table("r5_checks").count() == 2
        await model.create(_Plain, {"name": "x"})
        assert await model.query(_Plain).delete() == 1
        assert await db.table("r5_plain").count() == 0
        with pytest.raises(ValueError, match="soft deletes"):
            await model.query(_Plain).restore()
    await db.close()


async def test_model_query_increment_accepts_decimal() -> None:
    app, db = await _checks_app()
    async with app.scope():
        c = await model.create(_Check, {"host": "a", "balance": Decimal("10.10")})
        await model.query(_Check).where("id", model.key(c)).increment("balance", Decimal("0.20"))
        await db.table("r5_checks").where("id", model.key(c)).decrement("balance", Decimal("0.05"))
        fresh = await model.find_or_fail(_Check, model.key(c))
        # SQLite stores NUMERIC as REAL; Postgres keeps it exact.
        assert fresh.balance.quantize(Decimal("0.01")) == Decimal("10.25")
    await db.close()


def test_model_key_returns_typed_pk_and_rejects_unsaved() -> None:
    saved = _Plain(id=5, name="x")
    key: int = model.key(saved)
    assert key == 5
    with pytest.raises(ValueError, match="not been saved"):
        model.key(_Plain(name="y"))
    with pytest.raises(TypeError, match="str"):
        model.key(saved, str)
