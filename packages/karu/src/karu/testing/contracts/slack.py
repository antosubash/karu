"""Reusable backend-agnostic contract suite for ``karu.slack.SlackDriver`` drivers."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from karu.slack.types import (
    SlackDriver,
    SlackMessage,
    SlackReceipt,
    divider_block,
    section_block,
)
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_slack_driver"]


async def contract_slack_driver(
    driver: SlackDriver,
    *,
    inspect_sent: Callable[[], Sequence[SlackMessage]] | None = None,
) -> None:
    """Verify ``SlackDriver.send()`` handles plain text and Block Kit messages cleanly."""
    check(isinstance(driver, SlackDriver), "driver must satisfy karu.slack.SlackDriver")

    plain = SlackMessage(text="Contract Slack plain message.", channel="#alerts")
    r1 = await driver.send(plain)
    check(isinstance(r1, SlackReceipt), "send() must return a SlackReceipt")
    check(bool(r1.provider), "receipt.provider must be non-empty")

    rich = SlackMessage(
        text="Contract Slack rich fallback",
        channel="#ops",
        blocks=(
            section_block("*Deploy complete*"),
            divider_block(),
        ),
        username="KaruBot",
        thread_ts="1700000000.000100",
    )
    r2 = await driver.send(rich)
    check(isinstance(r2, SlackReceipt), "second send() must return a SlackReceipt")

    if inspect_sent is not None:
        recorded = list(inspect_sent())
        check(len(recorded) >= 2, "inspect_sent() must return at least 2 recorded Slack messages")
        tail = recorded[-2:]
        check(tail[0].text == "Contract Slack plain message.", "first Slack text mismatch")
        check(tail[0].channel == "#alerts", "first Slack channel mismatch")
        check(tail[1].channel == "#ops", "second Slack channel mismatch")
        check(len(tail[1].blocks) == 2, "second Slack blocks count mismatch")
        check(tail[1].username == "KaruBot", "second Slack username mismatch")
        check(tail[1].thread_ts == "1700000000.000100", "second Slack thread_ts mismatch")
