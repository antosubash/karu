"""AWS SQS queue driver using the SQS JSON 1.0 protocol and SigV4 over karu.httpclient."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from karu._internal.json import SecretStr, decode_json, encode_json, encode_json_str
from karu._internal.outbound import outbound_http_client, unwrap_secret, validate_https_url
from karu._internal.protocols import Clock
from karu._internal.sigv4 import sign_aws_v4, validate_aws_region
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.queue.contracts import JobEnvelope, QueueError, now_ts

__all__ = ["SQSDriver"]

_SQS_QUEUE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}(?:\.fifo)?$")
_SQS_CONTENT_TYPE = "application/x-amz-json-1.0"
_MAX_DELAY_SECONDS = 900
_MAX_VISIBILITY_TIMEOUT = 43200
_MAX_WAIT_TIME_SECONDS = 20
_BATCH_LIMIT = 10


def _validate_int_range(value: int, *, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < lo or value > hi:
        raise ValueError(
            f"SQSDriver {name} must be an integer between {lo} and {hi} (got {value!r})."
        )
    return value


def _clamp_seconds(seconds: float, maximum: int) -> int:
    if math.isnan(seconds) or math.isinf(seconds) or seconds <= 0.0:
        return 0
    return min(maximum, int(seconds + 1e-6))


def _encode_receipt(queue_url: str, receipt_handle: str) -> str:
    return encode_json_str([queue_url, receipt_handle])


def _decode_receipt(receipt_id: str) -> tuple[str, str]:
    try:
        decoded = decode_json(receipt_id)
    except Exception as exc:
        raise QueueError(f"Invalid SQS receipt_id: {receipt_id!r}.") from exc
    if (
        not isinstance(decoded, list)
        or len(decoded) != 2
        or not isinstance(decoded[0], str)
        or not isinstance(decoded[1], str)
        or not decoded[0]
        or not decoded[1]
    ):
        raise QueueError(f"Invalid SQS receipt_id: {receipt_id!r}.")
    return decoded[0], decoded[1]


def _extract_aws_error(status: int, body: bytes) -> str:
    if body:
        try:
            data = decode_json(body)
        except Exception:
            data = None
        if isinstance(data, Mapping):
            err_type = str(data.get("__type") or data.get("code") or "")
            msg = str(data.get("message") or data.get("Message") or "")
            detail = ": ".join(part for part in (err_type, msg) if part)
            if detail:
                return f"SQS API error (HTTP {status}): {detail}"
    return f"SQS API request failed with HTTP {status}."


@dataclass(slots=True)
class SQSDriver:
    """Async AWS SQS queue driver (JSON 1.0 protocol, SigV4 signed, zero boto3 dependency)."""

    is_shared: bool = field(default=True, init=False, repr=False)

    region: str = "us-east-1"
    access_key_id: str = ""
    secret_access_key: str | SecretStr = field(default="", repr=False)
    queue_url: str | None = field(default=None, kw_only=True)
    queue_prefix: str | None = field(default=None, kw_only=True)
    session_token: str | SecretStr | None = field(default=None, kw_only=True, repr=False)
    endpoint_url: str | None = field(default=None, kw_only=True)
    wait_time_seconds: int = field(default=0, kw_only=True)
    visibility_timeout: int = field(default=30, kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    clock: Clock | None = field(default=None, kw_only=True, repr=False)
    allow_http_for_testing: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        self.region = validate_aws_region(self.region, label="SQSDriver")
        self.access_key_id = self.access_key_id.strip()
        self.wait_time_seconds = _validate_int_range(
            self.wait_time_seconds, name="wait_time_seconds", lo=0, hi=_MAX_WAIT_TIME_SECONDS
        )
        self.visibility_timeout = _validate_int_range(
            self.visibility_timeout, name="visibility_timeout", lo=0, hi=_MAX_VISIBILITY_TIMEOUT
        )
        if isinstance(self.timeout, bool) or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError(
                f"SQSDriver timeout must be a positive finite number (got {self.timeout!r})."
            )

        if self.endpoint_url is not None and self.endpoint_url.strip():
            self.endpoint_url = validate_https_url(
                self.endpoint_url,
                label="SQSDriver endpoint_url",
                allow_http=self.allow_http_for_testing,
            )
        else:
            self.endpoint_url = None

        if self.queue_url is not None and self.queue_url.strip():
            self.queue_url = validate_https_url(
                self.queue_url, label="SQSDriver queue_url", allow_http=self.allow_http_for_testing
            )
        else:
            self.queue_url = None

        if self.queue_prefix is not None and self.queue_prefix.strip():
            self.queue_prefix = validate_https_url(
                self.queue_prefix,
                label="SQSDriver queue_prefix",
                allow_http=self.allow_http_for_testing,
            ).rstrip("/")
        else:
            self.queue_prefix = None

        if self.queue_url is None and self.queue_prefix is None and self.endpoint_url is None:
            raise ValueError(
                "SQSDriver requires at least one of queue_url, queue_prefix, or endpoint_url."
            )

    def resolve_queue_url(self, queue: str) -> str:
        """Resolve a logical Karu queue name to its full SQS QueueUrl."""
        cleaned = queue.strip()
        if not cleaned or not _SQS_QUEUE_NAME_RE.fullmatch(cleaned):
            raise QueueError(f"Invalid SQS queue name: {queue!r}.")
        if self.queue_prefix is not None:
            return f"{self.queue_prefix}/{cleaned}"
        if self.queue_url is not None:
            return self.queue_url
        base = self.endpoint_url or ""
        return f"{base.rstrip('/')}/{cleaned}"

    def _validate_receipt_queue_url(self, queue_url: str) -> str:
        try:
            validated = validate_https_url(
                queue_url,
                label="SQSDriver receipt queue_url",
                allow_http=self.allow_http_for_testing,
            )
        except ValueError as exc:
            raise QueueError(f"Invalid SQS receipt queue_url: {exc}") from exc

        if self.queue_prefix is not None:
            prefix = f"{self.queue_prefix}/"
            if not validated.startswith(prefix):
                raise QueueError(
                    f"SQS receipt queue_url {validated!r} does not match configured queue_prefix."
                )
            suffix = validated[len(prefix) :]
            if not _SQS_QUEUE_NAME_RE.fullmatch(suffix):
                raise QueueError(f"SQS receipt queue_url has invalid queue name: {suffix!r}.")
            return validated

        if self.queue_url is not None:
            if validated != self.queue_url:
                raise QueueError(
                    f"SQS receipt queue_url {validated!r} does not match configured queue_url."
                )
            return validated

        base = (self.endpoint_url or "").rstrip("/")
        prefix = f"{base}/"
        if not validated.startswith(prefix):
            raise QueueError(
                f"SQS receipt queue_url {validated!r} does not match configured endpoint_url."
            )
        suffix = validated[len(prefix) :]
        if not _SQS_QUEUE_NAME_RE.fullmatch(suffix):
            raise QueueError(f"SQS receipt queue_url has invalid queue name: {suffix!r}.")
        return validated

    async def _request(
        self,
        action: str,
        payload: Mapping[str, Any],
        *,
        queue_url: str,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        secret = unwrap_secret(self.secret_access_key)
        if not self.access_key_id or not secret.strip():
            raise QueueError("SQSDriver requires non-empty AWS credentials.")

        target_url = self.endpoint_url if self.endpoint_url is not None else queue_url
        body_bytes = encode_json(dict(payload))
        now_dt = self.clock.now() if self.clock is not None else None
        signed_headers = sign_aws_v4(
            "POST",
            target_url,
            service="sqs",
            region=self.region,
            access_key_id=self.access_key_id,
            secret_access_key=self.secret_access_key,
            session_token=self.session_token,
            headers={
                "Content-Type": _SQS_CONTENT_TYPE,
                "X-Amz-Target": f"AmazonSQS.{action}",
            },
            body=body_bytes,
            now=now_dt,
        )

        effective_timeout = self.timeout if timeout is None else timeout
        async with outbound_http_client(self.http_client, timeout=effective_timeout) as client:
            try:
                response = await client.post(
                    target_url,
                    content=body_bytes,
                    headers=signed_headers,
                )
            except (HttpClientError, HttpConnectionError) as exc:
                raise QueueError(f"SQS {action} request failed: {exc}") from exc

        raw_body = response.body
        if response.status < 200 or response.status >= 300:
            raise QueueError(_extract_aws_error(response.status, raw_body))

        if not raw_body:
            return {}
        try:
            decoded = decode_json(raw_body)
        except Exception as exc:
            raise QueueError(f"SQS {action} returned invalid JSON: {exc}") from exc
        if not isinstance(decoded, Mapping):
            raise QueueError(f"SQS {action} returned unexpected JSON payload.")
        return dict(decoded)

    async def push(self, envelope: JobEnvelope) -> str:
        queue_url = self.resolve_queue_url(envelope.queue)
        delay_seconds = _clamp_seconds(
            envelope.available_at - now_ts(self.clock), _MAX_DELAY_SECONDS
        )
        payload: dict[str, Any] = {
            "QueueUrl": queue_url,
            "MessageBody": envelope.to_json(),
        }
        if delay_seconds > 0:
            payload["DelaySeconds"] = delay_seconds
        data = await self._request("SendMessage", payload, queue_url=queue_url)
        return str(data.get("MessageId") or envelope.id)

    async def bulk(self, envelopes: Sequence[JobEnvelope]) -> list[str]:
        if not envelopes:
            return []
        now = now_ts(self.clock)
        results: list[str] = [""] * len(envelopes)
        by_queue: dict[str, list[tuple[int, JobEnvelope]]] = {}
        for idx, env in enumerate(envelopes):
            by_queue.setdefault(env.queue, []).append((idx, env))

        for queue_name, indexed_envs in by_queue.items():
            queue_url = self.resolve_queue_url(queue_name)
            for start in range(0, len(indexed_envs), _BATCH_LIMIT):
                chunk = indexed_envs[start : start + _BATCH_LIMIT]
                entries: list[dict[str, Any]] = []
                idx_by_entry_id: dict[str, tuple[int, JobEnvelope]] = {}
                for offset, (orig_idx, env) in enumerate(chunk):
                    entry_id = str(offset)
                    idx_by_entry_id[entry_id] = (orig_idx, env)
                    entry: dict[str, Any] = {
                        "Id": entry_id,
                        "MessageBody": env.to_json(),
                    }
                    delay_seconds = _clamp_seconds(env.available_at - now, _MAX_DELAY_SECONDS)
                    if delay_seconds > 0:
                        entry["DelaySeconds"] = delay_seconds
                    entries.append(entry)
                data = await self._request(
                    "SendMessageBatch",
                    {"QueueUrl": queue_url, "Entries": entries},
                    queue_url=queue_url,
                )
                failed = data.get("Failed") or []
                if failed:
                    raise QueueError(
                        f"SQS SendMessageBatch had {len(failed)} failed entry(ies): {failed!r}"
                    )
                for item in data.get("Successful") or ():
                    entry_id = str(item.get("Id", ""))
                    if entry_id in idx_by_entry_id:
                        orig_idx, env = idx_by_entry_id[entry_id]
                        results[orig_idx] = str(item.get("MessageId") or env.id)
                for orig_idx, env in chunk:
                    if not results[orig_idx]:
                        results[orig_idx] = env.id
        return results

    async def pop(self, queues: Sequence[str]) -> tuple[str, JobEnvelope] | None:
        for queue_name in queues:
            queue_url = self.resolve_queue_url(queue_name)
            poll_timeout = max(self.timeout, float(self.wait_time_seconds) + 5.0)
            data = await self._request(
                "ReceiveMessage",
                {
                    "QueueUrl": queue_url,
                    "MaxNumberOfMessages": 1,
                    "WaitTimeSeconds": self.wait_time_seconds,
                    "VisibilityTimeout": self.visibility_timeout,
                    "MessageSystemAttributeNames": ["ApproximateReceiveCount"],
                },
                queue_url=queue_url,
                timeout=poll_timeout,
            )
            messages = data.get("Messages")
            if not messages:
                continue
            msg = messages[0]
            receipt_handle = str(msg.get("ReceiptHandle") or "")
            body = msg.get("Body")
            if not receipt_handle or not isinstance(body, str):
                raise QueueError("SQS ReceiveMessage returned a malformed message.")
            try:
                env = JobEnvelope.from_json(body)
            except Exception as exc:
                raise QueueError(f"Failed to decode SQS JobEnvelope: {exc}") from exc
            attrs = msg.get("Attributes") or {}
            raw_count = attrs.get("ApproximateReceiveCount")
            try:
                receive_count = int(raw_count) if raw_count is not None else 0
            except (TypeError, ValueError):
                receive_count = 0
            updated = replace(env, attempts=max(env.attempts + 1, receive_count))
            return _encode_receipt(queue_url, receipt_handle), updated
        return None

    async def ack(self, receipt_id: str) -> None:
        raw_queue_url, receipt_handle = _decode_receipt(receipt_id)
        queue_url = self._validate_receipt_queue_url(raw_queue_url)
        await self._request(
            "DeleteMessage",
            {"QueueUrl": queue_url, "ReceiptHandle": receipt_handle},
            queue_url=queue_url,
        )

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> None:
        _ = envelope
        raw_queue_url, receipt_handle = _decode_receipt(receipt_id)
        queue_url = self._validate_receipt_queue_url(raw_queue_url)
        await self._request(
            "ChangeMessageVisibility",
            {
                "QueueUrl": queue_url,
                "ReceiptHandle": receipt_handle,
                "VisibilityTimeout": _clamp_seconds(float(delay), _MAX_VISIBILITY_TIMEOUT),
            },
            queue_url=queue_url,
        )

    async def size(self, queue: str = "default") -> int:
        queue_url = self.resolve_queue_url(queue)
        data = await self._request(
            "GetQueueAttributes",
            {
                "QueueUrl": queue_url,
                "AttributeNames": ["ApproximateNumberOfMessages"],
            },
            queue_url=queue_url,
        )
        attrs = data.get("Attributes") or {}
        try:
            return max(0, int(attrs.get("ApproximateNumberOfMessages", 0)))
        except (TypeError, ValueError) as exc:
            raise QueueError(f"SQS GetQueueAttributes returned invalid count: {attrs!r}") from exc

    async def clear(self, queue: str = "default") -> int:
        queue_url = self.resolve_queue_url(queue)
        count = await self.size(queue)
        await self._request(
            "PurgeQueue",
            {"QueueUrl": queue_url},
            queue_url=queue_url,
        )
        return count
