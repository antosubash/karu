"""Events + listeners, queued listener, queued mail (fakes and the real memory transport)."""

from __future__ import annotations

from auction.events import AuctionClosed, BidPlaced, Outbid
from auction.mail import SoldMail, WonMail
from auction_testkit import new_auction, signup
from karu.mail import MemoryTransport, SendMailJob
from karu.testing import TestClient


def _memory(client: TestClient) -> MemoryTransport:
    transport = client.app.mail.use("memory")
    assert isinstance(transport, MemoryTransport)
    return transport


async def test_bid_dispatches_events_with_fake(client: TestClient) -> None:
    seller, alice, bob = [await signup(client, n) for n in ("Sally Seller", "Alice", "Bob")]
    aid = (await new_auction(client, seller))["id"]
    with client.fake_events() as events:
        (
            await client.post_json(
                f"/api/auctions/{aid}/bids", {"amount": 1000}, headers=alice.headers
            )
        ).assert_created()
        events.assert_dispatched(BidPlaced)
        events.assert_not_dispatched(Outbid)  # nobody to outbid yet
        (
            await client.post_json(
                f"/api/auctions/{aid}/bids", {"amount": 1100}, headers=bob.headers
            )
        ).assert_created()
        events.assert_dispatched_times(BidPlaced, 2)
        events.assert_dispatched(
            Outbid, lambda e: e.previous_bidder_id == alice.id and e.new_amount == 1100
        )


async def test_outbid_sends_mail_through_queued_listener(client: TestClient) -> None:
    seller, alice, bob = [await signup(client, n) for n in ("Sally Seller", "Alice", "Bob")]
    aid = (await new_auction(client, seller))["id"]
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 1000}, headers=alice.headers)
    ).assert_created()
    assert _memory(client).messages == []
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 1500}, headers=bob.headers)
    ).assert_created()
    await client.wait_background()
    [msg] = _memory(client).messages
    assert [a.email for a in msg.to] == [alice.email]
    assert "outbid" in msg.subject.lower()
    assert "$15.00" in (msg.text or "")  # number.cents() inside the Jinja text view


async def test_outbid_listener_is_registered_as_queued(client: TestClient) -> None:
    listed = await client.command().run("event:list")
    assert listed.exit_code == 0
    assert "auction.mail_outbid" in listed.output
    assert "queued" in listed.output.lower()


async def test_closing_queues_won_and_sold_mail(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller, title="Brass Lamp"))["id"]
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 2500}, headers=alice.headers)
    ).assert_created()
    with client.fake_mail() as mail:
        (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
        mail.assert_queued(WonMail)
        mail.assert_queued(SoldMail)
        assert len(mail.queued_messages()) == 2
        assert {m.to[0].email for m in mail.queued_messages()} == {alice.email, seller.email}
    # without the fake the sync queue driver executes SendMailJob and the memory transport records it
    aid2 = (await new_auction(client, seller, title="Oak Desk"))["id"]
    (
        await client.post_json(
            f"/api/auctions/{aid2}/bids", {"amount": 3000}, headers=alice.headers
        )
    ).assert_created()
    _memory(client).clear()
    (await client.post(f"/api/auctions/{aid2}/close", headers=seller.headers)).assert_ok()
    subjects = sorted(m.subject for m in _memory(client).messages)
    assert subjects == ["You won Oak Desk!", "Your auction Oak Desk has closed"]


async def test_closed_event_carries_winner(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller))["id"]
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 2500}, headers=alice.headers)
    ).assert_created()
    with client.fake_events() as events:
        (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
        events.assert_dispatched(
            AuctionClosed, lambda e: e.winner_id == alice.id and e.amount == 2500
        )


async def test_no_bids_means_only_the_seller_is_mailed(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    aid = (await new_auction(client, seller))["id"]
    _memory(client).clear()
    (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
    [msg] = _memory(client).messages
    assert "no bids" in (msg.text or "")


def test_send_mail_job_name_is_stable() -> None:
    assert SendMailJob.__karu_job_name__ == "karu.mail.send"
