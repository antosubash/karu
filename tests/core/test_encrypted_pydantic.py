"""Pydantic BaseModel validation, fail-closed JSON, and OpenAPI schema for Encrypted[T]."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

from karu import App, Options, Routes
from karu.crypt import Encrypted
from karu.jsonlib import dumps
from karu.openapi import generate_openapi, openapi
from karu.routing import Router
from karu.web import Request, Response, json_response


class SecretInput(BaseModel):
    api_key: Encrypted[str]
    pin: Encrypted[int]
    optional_note: Encrypted[str] | None = None


def test_encrypted_pydantic_validation_and_redaction() -> None:
    model = SecretInput(api_key="sk-live-secret", pin="1234")  # type: ignore[arg-type]
    assert isinstance(model.api_key, Encrypted)
    assert model.api_key.value == "sk-live-secret"
    assert isinstance(model.pin, Encrypted)
    assert model.pin.value == 1234
    assert model.optional_note is None

    # Accepts an already-wrapped Encrypted[T] and validates its inner value.
    wrapped = SecretInput(
        api_key=Encrypted("sk-already-wrapped"),
        pin=Encrypted(9876),
        optional_note=Encrypted("note"),
    )
    assert wrapped.api_key.value == "sk-already-wrapped"
    assert wrapped.pin.value == 9876
    assert wrapped.optional_note is not None
    assert wrapped.optional_note.value == "note"

    # Validates JSON input cleanly.
    from_json = SecretInput.model_validate_json('{"api_key": "sk-json", "pin": 42}')
    assert isinstance(from_json.api_key, Encrypted)
    assert from_json.api_key.value == "sk-json"
    assert from_json.pin.value == 42

    # Rejects invalid inner types both raw and wrapped.
    with pytest.raises(ValidationError):
        SecretInput(api_key="ok", pin="not-an-int")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        SecretInput(api_key=Encrypted(123), pin=1)  # type: ignore[arg-type]

    # Never leaks plaintext in repr() or str().
    assert "sk-live-secret" not in repr(model)
    assert "sk-live-secret" not in str(model)
    assert "1234" not in repr(model)
    assert "1234" not in str(model)


def test_encrypted_pydantic_fail_closed_json_serialization() -> None:
    model = SecretInput(api_key="sk-top-secret", pin=777)  # type: ignore[arg-type]

    # Python mode keeps the Encrypted wrapper intact.
    dumped = model.model_dump(mode="python")
    assert isinstance(dumped["api_key"], Encrypted)
    assert dumped["api_key"].value == "sk-top-secret"

    # JSON serialization fails closed everywhere.
    with pytest.raises(PydanticSerializationError, match="Refusing to serialize secret value"):
        model.model_dump(mode="json")
    with pytest.raises(PydanticSerializationError, match="Refusing to serialize secret value"):
        model.model_dump_json()
    with pytest.raises(TypeError, match="Refusing to serialize secret value"):
        dumps(model)


async def test_encrypted_pydantic_json_schema_and_openapi() -> None:
    json_schema = SecretInput.model_json_schema()
    assert json_schema["properties"]["api_key"]["type"] == "string"
    assert json_schema["properties"]["api_key"]["format"] == "password"
    assert json_schema["properties"]["api_key"]["writeOnly"] is True
    assert json_schema["properties"]["pin"]["type"] == "integer"
    assert json_schema["properties"]["pin"]["format"] == "password"
    assert json_schema["properties"]["pin"]["writeOnly"] is True

    @openapi(request_body=SecretInput)
    async def store_secret(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    def api_routes(r: Router) -> None:
        r.post("/secrets", store_secret)

    app = App(Options(routes=Routes(api=api_routes)))
    try:
        spec = generate_openapi(app)
        props = spec["components"]["schemas"]["SecretInput"]["properties"]
        assert props["api_key"]["type"] == "string"
        assert props["api_key"]["format"] == "password"
        assert props["api_key"]["writeOnly"] is True
        assert props["pin"]["type"] == "integer"
        assert props["pin"]["format"] == "password"
        assert props["pin"]["writeOnly"] is True
    finally:
        await app.close()
