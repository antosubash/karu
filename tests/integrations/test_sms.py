"""Integration and contract tests for karu.sms drivers and SmsFake."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from karu import App, Options, sms
from karu._internal.errors import StartupError
from karu.config.env import read_testing_env
from karu.sms import (
    LogSmsDriver,
    MemorySmsDriver,
    PendingSms,
    SmsError,
    SmsManager,
    SmsMessage,
    TelnyxSmsDriver,
    TwilioSmsDriver,
    VonageSmsDriver,
    normalize,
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


async def test_telnyx_sms_driver_contract_boot_and_errors() -> None:
    with pytest.raises(ValueError, match="https://"):
        TelnyxSmsDriver(
            api_key="KEY_secret",
            from_number="+15551112222",
            endpoint_url="http://telnyx.local/v2/messages",
        )

    driver = TelnyxSmsDriver(
        api_key="KEY_super_secret_telnyx",
        from_number="+15551112222",
        messaging_profile_id="prof-123",
    )
    assert "KEY_super_secret_telnyx" not in repr(driver)

    captured: list[Any] = []

    def handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response(
            {"data": {"id": "tel-001", "to": [{"status": "queued"}]}},
            status=200,
        )

    with HttpFake() as http:
        http.fake("https://api.telnyx.com/v2/messages", handler)
        await contract_sms_driver(driver)
        http.assert_sent_count(2)

    assert captured[0].headers["authorization"] == "Bearer KEY_super_secret_telnyx"
    payload = json.loads(captured[0].content.decode("utf-8"))
    assert payload == {
        "from": "+15551112222",
        "to": "+15550001111",
        "text": "Contract SMS one.",
        "messaging_profile_id": "prof-123",
    }

    with HttpFake() as http:
        http.fake(
            "https://api.telnyx.com/v2/messages",
            HttpFake.response({"errors": [{"title": "Unauthorized"}]}, status=401),
        )
        with pytest.raises(SmsError, match="HTTP 401"):
            await driver.send(SmsMessage(to="+15550001111", body="fail"))

    # Env + boot wiring for SMS_DRIVER=telnyx
    app = App(
        Options(
            env=read_testing_env(
                {
                    "SMS_DRIVER": "telnyx",
                    "SMS_FROM": "+15559990000",
                    "TELNYX_API_KEY": "KEY_boot_secret",
                    "TELNYX_MESSAGING_PROFILE_ID": "prof-boot",
                }
            )
        )
    )
    try:
        assert isinstance(app.sms.driver, TelnyxSmsDriver)
        assert app.sms.driver.from_number == "+15559990000"
        assert app.sms.driver.messaging_profile_id == "prof-boot"
    finally:
        await app.close()

    # Fail-fast when SMS_DRIVER=telnyx lacks TELNYX_API_KEY
    with pytest.raises(StartupError, match="TELNYX_API_KEY"):
        App(Options(env=read_testing_env({"SMS_DRIVER": "telnyx"})))


def test_sms_normalize_e164_valid_and_invalid() -> None:
    assert normalize("+1 (555) 123-4567") == "+15551234567"
    assert normalize("0043 660 123 4567") == "+436601234567"
    assert normalize("(555) 234-5678", default_country_code="1") == "+15552345678"
    assert normalize("0660-123-4567", default_country_code="+43") == "+436601234567"
    # Exact E.164 length boundaries: 7 digits min, 15 digits max
    assert normalize("+1234567") == "+1234567"
    assert normalize("+123456789012345") == "+123456789012345"

    for bad in (
        "",
        "   ",
        "555-1234",
        "+0123456789",
        "+123",
        "+123456",
        "+1234567890123456",
        "+1-abc-4567",
        "+1\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669\u0660",
    ):
        with pytest.raises(ValueError):
            normalize(bad)

    for bad_cc in ("4\u0663", "++43"):
        with pytest.raises(ValueError):
            normalize("6601234567", default_country_code=bad_cc)


async def test_sms_manager_fluent_to_and_use_helpers() -> None:
    primary = MemorySmsDriver()
    secondary = MemorySmsDriver()
    tertiary = MemorySmsDriver()
    manager = SmsManager(primary, default_from="+15550000001", drivers={"Backup": secondary})
    manager.register_driver("TelnyxUS", tertiary)

    pending = manager.to("+15551112222")
    assert isinstance(pending, PendingSms)
    receipt = await pending.from_("+15559998888").with_metadata({"tag": "otp"}).send("Hello fluent")
    assert receipt.provider == "memory"
    assert len(primary.messages) == 1
    assert primary.messages[0].to == "+15551112222"
    assert primary.messages[0].from_ == "+15559998888"
    assert primary.messages[0].body == "Hello fluent"
    assert primary.messages[0].metadata == {"tag": "otp"}

    # Case-insensitive and whitespace-trimmed lookups work for both __init__ and register_driver
    await manager.use("  backup ").to("+15553334444").send("Via backup")
    assert len(secondary.messages) == 1
    assert secondary.messages[0].from_ == "+15550000001"
    assert secondary.messages[0].body == "Via backup"

    await manager.use("telnyxus").to("+15554445555").send("Via tertiary")
    assert len(tertiary.messages) == 1

    adhoc = MemorySmsDriver()
    await manager.use(adhoc).to("+15556667777").send("Via adhoc")
    assert len(adhoc.messages) == 1

    with pytest.raises(SmsError, match="not registered"):
        manager.use("nonexistent")
