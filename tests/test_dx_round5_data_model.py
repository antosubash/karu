"""Round-5 DX regressions: encrypted SecretStr columns, bulk model writes, typed keys."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

import pydantic
import pytest

from karu import model
from karu._internal.json import SecretStr
from karu.crypt import Encrypted
from karu.crypt.encrypter import Encrypter, generate_key
from karu.model.hydrate import dehydrate_insert, hydrate_row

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
