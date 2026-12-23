"""Integration and contract tests for karu.sms drivers and SmsFake."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from karu import App, Options, sms
from karu.sms import (
    LogSmsDriver,
    MemorySmsDriver,
    SmsError,
    SmsMessage,
    TwilioSmsDriver,
    VonageSmsDriver,
)
from karu.testing import HttpFake, TestClient
from karu.testing.contracts import contract_sms_driver


async def test_sms_memory_and_log_drivers_satisfy_contract() -> None:
    mem = MemorySmsDriver()
    await contract_sms_driver(mem, inspect_sent=lambda: mem.messages)

    log_drv = LogSmsDriver()
    await contract_sms_driver(log_drv)


def test_sms_message_and_driver_url_validation() -> None:
    with pytest.raises(ValueError, match="'to'"):
        SmsMessage(to="   ", body="hello")
    with pytest.raises(ValueError, match="body"):
        SmsMessage(to="+15550001111", body="   ")

    with pytest.raises(ValueError, match="account_sid"):
        TwilioSmsDriver(account_sid="AC123/evil", auth_token="tok", from_number="+1555")
    with pytest.raises(ValueError, match="https://"):
        TwilioSmsDriver(
            account_sid="AC123",
            auth_token="tok",
            from_number="+1555",
            endpoint_url="http://twilio.local/msg",
        )
    with pytest.raises(ValueError, match="https://"):
        TwilioSmsDriver(
            account_sid="AC123",
            auth_token="tok",
            from_number="+1555",
            endpoint_url="https://",
        )
    local_twilio = TwilioSmsDriver(
        account_sid="AC123",
        auth_token="tok",
        from_number="+1555",
        endpoint_url="http://localhost:9000/msg",
        allow_http_for_testing=True,
    )
    assert local_twilio.endpoint == "http://localhost:9000/msg"

    with pytest.raises(ValueError, match="https://"):
        VonageSmsDriver(
            api_key="k",
            api_secret="s",
            from_number="Karu",
            endpoint_url="http://vonage.local/sms",
        )
    with pytest.raises(ValueError, match="https://"):
        VonageSmsDriver(
            api_key="k",
            api_secret="s",
            from_number="Karu",
            endpoint_url="https://",
        )
    local_vonage = VonageSmsDriver(
        api_key="k",
        api_secret="s",
        from_number="Karu",
        endpoint_url="http://localhost:9001/sms",
        allow_http_for_testing=True,
    )
    assert local_vonage.endpoint == "http://localhost:9001/sms"


async def test_twilio_sms_driver_contract_auth_and_errors() -> None:
    driver = TwilioSmsDriver(
        account_sid="AC123456",
        auth_token="super-secret-twilio-token",
        from_number="+15551112222",
    )
    assert "super-secret-twilio-token" not in repr(driver)

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"sid": "SM999", "status": "queued"}, status=201)

    with HttpFake() as http:
        http.fake("https://api.twilio.com/2010-04-01/Accounts/AC123456/Messages.json", handler)
        await contract_sms_driver(driver)
        http.assert_sent_count(2)

    expected_basic = base64.b64encode(b"AC123456:super-secret-twilio-token").decode("ascii")
    assert captured[0].headers["authorization"] == f"Basic {expected_basic}"
    assert b"To=%2B15550001111" in captured[0].content
    assert b"From=%2B15551112222" in captured[0].content

    with HttpFake() as http:
        http.fake(
            "https://api.twilio.com/*",
            HttpFake.response({"message": "Unauthorized"}, status=401),
        )
        with pytest.raises(SmsError, match="HTTP 401"):
            await driver.send(SmsMessage(to="+15550001111", body="fail"))

    with HttpFake() as http:
        http.fake(
            "https://api.twilio.com/*",
            HttpFake.response("<html>proxy error</html>", status=200),
        )
        with pytest.raises(SmsError, match="invalid JSON"):
            await driver.send(SmsMessage(to="+15550001111", body="bad json"))


async def test_vonage_sms_driver_contract_and_errors() -> None:
    driver = VonageSmsDriver(
        api_key="vonage-key",
        api_secret="vonage-secret-value",
        from_number="KaruApp",
    )
    assert "vonage-secret-value" not in repr(driver)

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response(
            {"messages": [{"status": "0", "message-id": "von-001"}]},
            status=200,
        )

    with HttpFake() as http:
        http.fake("https://rest.nexmo.com/sms/json", handler)
        await contract_sms_driver(driver)
        http.assert_sent_count(2)

    payload = json.loads(captured[0].content.decode("utf-8"))
    assert payload["api_key"] == "vonage-key"
    assert payload["api_secret"] == "vonage-secret-value"
    assert payload["from"] == "KaruApp"
    assert payload["to"] == "+15550001111"

    with HttpFake() as http:
        http.fake(
            "https://rest.nexmo.com/sms/json",
            HttpFake.response(
                {"messages": [{"status": "2", "error-text": "Missing params"}]},
                status=200,
            ),
        )
        with pytest.raises(SmsError, match="Missing params"):
            await driver.send(SmsMessage(to="+15550001111", body="fail"))

    # Fail closed on empty/malformed 200 payloads and non-JSON responses
    for bad_body in ({}, {"messages": []}, {"messages": [{}]}, "<html>proxy</html>"):
        with HttpFake() as http:
            http.fake("https://rest.nexmo.com/sms/json", HttpFake.response(bad_body, status=200))
            with pytest.raises(SmsError):
                await driver.send(SmsMessage(to="+15550001111", body="malformed"))


async def test_sms_fake_and_module_helper() -> None:
    app = App(Options())
    try:
        async with TestClient(app) as client:
            with client.fake_sms() as fake:
                fake.assert_nothing_sent()
                async with app.scope():
                    await sms.send("+15550009999", "Code: 4242")
                fake.assert_count(1)
                fake.assert_sent(lambda m: "4242" in m.body)
                fake.assert_sent_to("+15550009999")
                with pytest.raises(AssertionError):
                    fake.assert_sent_to("+15550000000")
    finally:
        await app.close()
