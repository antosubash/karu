"""Tests for AWS SQSDriver (JSON 1.0 protocol, SigV4 signing, batching, contract)."""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.queue import JobEnvelope, QueueError, SQSDriver
from karu.queue.contracts import now_ts
from karu.testing import HttpFake
from karu.testing.contracts import contract_queue_driver


@dataclass(slots=True)
class _MockSQSMessage:
    message_id: str
    body: str
    available_at: float
    receive_count: int = 0
    receipt_handle: str | None = None
    invisible_until: float = 0.0


@dataclass
class _MockSQSServer:
    queues: dict[str, list[_MockSQSMessage]] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, Any], dict[str, str]]] = field(default_factory=list)
    fail_batch_ids: set[str] = field(default_factory=set)

    def handle(self, request: httpx.Request) -> httpx.Response:
        target = request.headers.get("x-amz-target", "")
        action = target.removeprefix("AmazonSQS.")
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        self.requests.append((action, body, dict(request.headers)))
        qurl = str(body.get("QueueUrl", ""))
        now = time.time()

        if action == "SendMessage":
            msg = self._make_msg(body["MessageBody"], int(body.get("DelaySeconds", 0)), now)
            self.queues.setdefault(qurl, []).append(msg)
            return HttpFake.response({"MessageId": msg.message_id})

        if action == "SendMessageBatch":
            successful: list[dict[str, str]] = []
            failed: list[dict[str, Any]] = []
            for entry in body.get("Entries", []):
                eid = str(entry["Id"])
                if eid in self.fail_batch_ids:
                    failed.append({"Id": eid, "Code": "InternalError", "Message": "forced failure"})
                    continue
                msg = self._make_msg(entry["MessageBody"], int(entry.get("DelaySeconds", 0)), now)
                self.queues.setdefault(qurl, []).append(msg)
                successful.append({"Id": eid, "MessageId": msg.message_id})
            return HttpFake.response({"Successful": successful, "Failed": failed})

        if action == "ReceiveMessage":
            vis = int(body.get("VisibilityTimeout", 30))
            msgs = self.queues.get(qurl, [])
            for msg in msgs:
                if msg.available_at <= now and msg.invisible_until <= now:
                    msg.receive_count += 1
                    msg.receipt_handle = f"rh-{uuid.uuid4().hex}"
                    msg.invisible_until = now + vis
                    return HttpFake.response(
                        {
                            "Messages": [
                                {
                                    "MessageId": msg.message_id,
                                    "ReceiptHandle": msg.receipt_handle,
                                    "Body": msg.body,
                                    "Attributes": {
                                        "ApproximateReceiveCount": str(msg.receive_count)
                                    },
                                }
                            ]
                        }
                    )
            return HttpFake.response({})

        if action == "DeleteMessage":
            handle = str(body.get("ReceiptHandle", ""))
            msgs = self.queues.get(qurl, [])
            self.queues[qurl] = [m for m in msgs if m.receipt_handle != handle]
            return HttpFake.response({})

        if action == "ChangeMessageVisibility":
            handle = str(body.get("ReceiptHandle", ""))
            vis = int(body.get("VisibilityTimeout", 0))
            for msg in self.queues.get(qurl, []):
                if msg.receipt_handle == handle:
                    msg.invisible_until = now + vis
                    if vis == 0:
                        msg.available_at = min(msg.available_at, now)
                    break
            return HttpFake.response({})

        if action == "GetQueueAttributes":
            msgs = self.queues.get(qurl, [])
            visible = sum(1 for m in msgs if m.invisible_until <= now)
            return HttpFake.response({"Attributes": {"ApproximateNumberOfMessages": str(visible)}})

        if action == "PurgeQueue":
            self.queues[qurl] = []
            return HttpFake.response({})

        return HttpFake.response(
            {"__type": "InvalidAction", "message": f"Unknown action {action}"},
            status=400,
        )

    @staticmethod
    def _make_msg(body_str: str, delay_seconds: int, now: float) -> _MockSQSMessage:
        avail = now + delay_seconds
        if delay_seconds == 0:
            with contextlib.suppress(Exception):
                parsed = json.loads(body_str)
                env_avail = float(parsed.get("available_at", 0.0))
                if env_avail > now:
                    avail = env_avail
        return _MockSQSMessage(
            message_id=f"msg-{uuid.uuid4().hex[:12]}",
            body=body_str,
            available_at=avail,
        )


def _make_driver(**overrides: Any) -> SQSDriver:
    defaults: dict[str, Any] = {
        "region": "us-east-1",
        "access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "secret_access_key": SecretStr("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
        "queue_prefix": "https://sqs.us-east-1.amazonaws.com/123456789012",
    }
    defaults.update(overrides)
    return SQSDriver(**defaults)


async def test_sqs_driver_passes_queue_driver_contract() -> None:
    server = _MockSQSServer()
    driver = _make_driver()
    with HttpFake().fake("https://sqs.us-east-1.amazonaws.com/*", server.handle):
        await contract_queue_driver(driver, queue="contract_q")


async def test_sqs_driver_sigv4_headers_and_secret_redaction() -> None:
    server = _MockSQSServer()
    driver = _make_driver(
        session_token=SecretStr("session-tok-secret"),
        endpoint_url="http://localhost:9324",
        queue_prefix="http://localhost:9324/000000000000",
        allow_http_for_testing=True,
    )
    rendered = repr(driver)
    assert "wJalrXUtnFEMI" not in rendered
    assert "session-tok-secret" not in rendered

    now = now_ts()
    env = JobEnvelope(
        id="job-1",
        job_name="app.jobs.Notify",
        payload={"user_id": 7},
        queue="emails",
        available_at=now,
        created_at=now,
    )
    with HttpFake().fake("http://localhost:9324*", server.handle):
        msg_id = await driver.push(env)

    assert msg_id.startswith("msg-")
    assert len(server.requests) == 1
    action, body, headers = server.requests[0]
    assert action == "SendMessage"
    assert body["QueueUrl"] == "http://localhost:9324/000000000000/emails"
    lower_headers = {k.lower(): v for k, v in headers.items()}
    assert lower_headers["content-type"] == "application/x-amz-json-1.0"
    assert lower_headers["x-amz-target"] == "AmazonSQS.SendMessage"
    assert lower_headers["x-amz-security-token"] == "session-tok-secret"
    auth = lower_headers["authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/")
    assert "/us-east-1/sqs/aws4_request," in auth


async def test_sqs_driver_bulk_chunks_in_batches_of_10() -> None:
    server = _MockSQSServer()
    driver = _make_driver()
    now = now_ts()
    envelopes = [
        JobEnvelope(
            id=f"j-{i}",
            job_name="app.jobs.Work",
            payload={"i": i},
            queue="default" if i % 2 == 0 else "low",
            available_at=now,
            created_at=now,
        )
        for i in range(25)
    ]

    with HttpFake().fake("https://sqs.us-east-1.amazonaws.com/*", server.handle):
        ids = await driver.bulk(envelopes)
        assert len(ids) == 25
        assert all(mid.startswith("msg-") for mid in ids)
        assert await driver.size("default") == 13
        assert await driver.size("low") == 12

    batch_calls = [req for req in server.requests if req[0] == "SendMessageBatch"]
    assert len(batch_calls) == 4  # 13 -> 10+3, 12 -> 10+2
    for _, body, _ in batch_calls:
        assert 1 <= len(body["Entries"]) <= 10


async def test_sqs_driver_clamps_delay_and_visibility_timeout() -> None:
    server = _MockSQSServer()
    clock = FrozenClock()
    clock.freeze()
    driver = _make_driver(clock=clock)
    now = now_ts(clock)

    envs = [
        JobEnvelope(
            id="a", job_name="j", payload={}, queue="q", available_at=now - 10, created_at=now
        ),
        JobEnvelope(
            id="b", job_name="j", payload={}, queue="q", available_at=now + 45, created_at=now
        ),
        JobEnvelope(
            id="c", job_name="j", payload={}, queue="q", available_at=now + 2500, created_at=now
        ),
    ]
    with HttpFake().fake("https://sqs.us-east-1.amazonaws.com/*", server.handle):
        for env in envs:
            await driver.push(env)
        popped = await driver.pop(["q"])
        assert popped is not None
        receipt_id, got = popped
        await driver.release(receipt_id, got, delay=99999.0)

    send_bodies = [body for action, body, _ in server.requests if action == "SendMessage"]
    assert "DelaySeconds" not in send_bodies[0]
    assert send_bodies[1]["DelaySeconds"] == 45
    assert send_bodies[2]["DelaySeconds"] == 900

    vis_bodies = [
        body for action, body, _ in server.requests if action == "ChangeMessageVisibility"
    ]
    assert vis_bodies[0]["VisibilityTimeout"] == 43200


async def test_sqs_driver_validation_and_error_wrapping() -> None:
    with pytest.raises(ValueError, match="region"):
        SQSDriver(region="BAD REGION!", queue_url="https://sqs.us-east-1.amazonaws.com/1/q")
    with pytest.raises(ValueError, match="at least one"):
        SQSDriver(region="us-east-1")
    with pytest.raises(ValueError, match="wait_time_seconds"):
        _make_driver(wait_time_seconds=25)
    with pytest.raises(ValueError, match="visibility_timeout"):
        _make_driver(visibility_timeout=50000)

    no_creds = SQSDriver(
        region="us-east-1",
        queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/default",
    )
    now = now_ts()
    env = JobEnvelope(
        id="e1", job_name="j", payload={}, queue="default", available_at=now, created_at=now
    )
    with pytest.raises(QueueError, match="credentials"):
        await no_creds.push(env)

    driver = _make_driver()
    with pytest.raises(QueueError, match="Invalid SQS receipt_id"):
        await driver.ack("not-json-receipt")

    with (
        HttpFake().fake(
            "https://sqs.us-east-1.amazonaws.com/*",
            HttpFake.response(
                {"__type": "AWS.SimpleQueueService.NonExistentQueue", "message": "Queue missing"},
                status=400,
            ),
        ),
        pytest.raises(QueueError, match="NonExistentQueue"),
    ):
        await driver.push(env)

    server = _MockSQSServer(fail_batch_ids={"0"})
    with (
        HttpFake().fake("https://sqs.us-east-1.amazonaws.com/*", server.handle),
        pytest.raises(QueueError, match="failed entry"),
    ):
        await driver.bulk([env])


async def test_sqs_driver_security_and_boundary_validation() -> None:
    # Exact valid boundary values succeed
    d_zero = _make_driver(wait_time_seconds=0, visibility_timeout=0)
    assert d_zero.wait_time_seconds == 0
    assert d_zero.visibility_timeout == 0
    d_max = _make_driver(wait_time_seconds=20, visibility_timeout=43200)
    assert d_max.wait_time_seconds == 20
    assert d_max.visibility_timeout == 43200

    # Lower bounds, bools, and invalid timeouts are rejected
    for bad_wait in (-1, 21, True):
        with pytest.raises(ValueError, match="wait_time_seconds"):
            _make_driver(wait_time_seconds=bad_wait)
    for bad_vis in (-1, 43201, True):
        with pytest.raises(ValueError, match="visibility_timeout"):
            _make_driver(visibility_timeout=bad_vis)
    for bad_timeout in (0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="timeout"):
            _make_driver(timeout=bad_timeout)

    # Queue name validation rejects traversal/query/fragment injection and allows .fifo
    driver = _make_driver()
    assert (
        driver.resolve_queue_url("orders-1_a.fifo")
        == "https://sqs.us-east-1.amazonaws.com/123456789012/orders-1_a.fifo"
    )
    for bad_queue in ("", " ", "../other", "a/b", "q?x=1", "q#frag", "a" * 81):
        with pytest.raises(QueueError, match="Invalid SQS queue name"):
            driver.resolve_queue_url(bad_queue)

    # Crafted receipt_ids targeting foreign hosts, http://, or traversing prefix are rejected
    now = now_ts()
    env = JobEnvelope(
        id="e1", job_name="j", payload={}, queue="default", available_at=now, created_at=now
    )
    crafted_receipts = [
        json.dumps(["https://evil.example.com/123/default", "rh-1"]),
        json.dumps(["http://sqs.us-east-1.amazonaws.com/123456789012/default", "rh-1"]),
        json.dumps(["https://sqs.us-east-1.amazonaws.com/123456789012/../other", "rh-1"]),
        json.dumps(["https://sqs.us-east-1.amazonaws.com/123456789012/a/b", "rh-1"]),
    ]
    for bad_receipt in crafted_receipts:
        with pytest.raises(QueueError, match="receipt queue_url"):
            await driver.ack(bad_receipt)
        with pytest.raises(QueueError, match="receipt queue_url"):
            await driver.release(bad_receipt, env, delay=5.0)

    # Single-queue mode rejects receipt_ids for any other queue_url
    single = SQSDriver(
        region="us-east-1",
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/only",
    )
    with pytest.raises(QueueError, match="does not match configured queue_url"):
        await single.ack(
            json.dumps(["https://sqs.us-east-1.amazonaws.com/123456789012/other", "rh-1"])
        )


async def test_sqs_driver_long_polling_timeout_exceeds_wait_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import karu.queue.sqs as sqs_mod

    seen_timeouts: list[float] = []
    real_ctx = sqs_mod.outbound_http_client

    def _spy_outbound(client: Any, *, timeout: float) -> Any:
        seen_timeouts.append(timeout)
        return real_ctx(client, timeout=timeout)

    monkeypatch.setattr(sqs_mod, "outbound_http_client", _spy_outbound)

    driver = _make_driver(wait_time_seconds=20, timeout=15.0)
    server = _MockSQSServer()
    with HttpFake().fake("https://sqs.us-east-1.amazonaws.com/*", server.handle):
        assert await driver.pop(["default"]) is None

    assert len(seen_timeouts) == 1
    assert seen_timeouts[0] >= 25.0
