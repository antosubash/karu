"""ChannelHub over WebSocket (public / private / presence), SSE fallback, cross-node relay."""

from __future__ import annotations

from auction.realtime.hub import Realtime
from auction.realtime.relay import Relay
from auction_testkit import Account, WSSession, new_auction, signup
from karu.testing import TestClient


async def _bid(client: TestClient, aid: int, who: Account, amount: int) -> None:
    res = await client.post_json(
        f"/api/auctions/{aid}/bids",
        {"amount": amount},
        headers=who.headers,
    )
    res.assert_created()


async def test_public_channel_receives_bids_without_bidder_identity(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller))["id"]
    async with WSSession(client) as guest:  # no token => guest
        assert (await guest.recv())["event"] == "welcome"
        await guest.send(action="subscribe", channel="auctions")
        assert (await guest.recv())["event"] == "subscribed"
        await _bid(client, aid, alice, 1500)
        frame = await guest.recv_event("bid.placed")
        assert frame["channel"] == "auctions"
        assert frame["data"]["amount"] == 1500 and "bidder_id" not in frame["data"]


async def test_private_channel_is_authorized_by_policy(client: TestClient) -> None:
    seller, alice, eve = [await signup(client, n) for n in ("Sally Seller", "Alice", "Eve")]
    aid = (await new_auction(client, seller))["id"]
    channel = f"private-auction.{aid}"
    async with WSSession(client, f"token={eve.token}") as ws_eve:
        await ws_eve.recv()
        await ws_eve.send(action="subscribe", channel=channel)
        assert (await ws_eve.recv())["event"] == "subscription.denied"
    async with WSSession(client) as guest:  # guests fail closed (private- prefix)
        await guest.recv()
        await guest.send(action="subscribe", channel=channel)
        assert (await guest.recv())["event"] == "subscription.denied"
    async with WSSession(client, f"token={seller.token}") as ws_seller:
        await ws_seller.recv()
        await ws_seller.send(action="subscribe", channel=channel)
        assert (await ws_seller.recv())["event"] == "subscribed"
        await _bid(client, aid, alice, 1200)
        frame = await ws_seller.recv_event("bid.placed")
        assert frame["data"]["bidder_id"] == alice.id  # seller sees who bid
    # a bidder qualifies by having bid; a watcher qualifies by watching
    async with WSSession(client, f"token={alice.token}") as ws_alice:
        await ws_alice.recv()
        await ws_alice.send(action="subscribe", channel=channel)
        assert (await ws_alice.recv())["event"] == "subscribed"
    (
        await client.post_json("/api/watchlist", {"auction_id": aid}, headers=eve.headers)
    ).assert_created()
    async with WSSession(client, f"token={eve.token}") as ws_eve:
        await ws_eve.recv()
        await ws_eve.send(action="subscribe", channel=channel)
        assert (await ws_eve.recv())["event"] == "subscribed"


async def test_presence_roster_join_and_leave(client: TestClient) -> None:
    seller, alice, bob = [await signup(client, n) for n in ("Sally Seller", "Alice", "Bob")]
    aid = (await new_auction(client, seller))["id"]
    channel = f"presence-auction.{aid}"
    async with WSSession(client, f"token={alice.token}") as ws_a:
        await ws_a.recv()
        await ws_a.send(action="subscribe", channel=channel)
        joined = await ws_a.recv_event("presence.joined")
        assert [m["info"]["name"] for m in joined["data"]["members"]] == ["Alice"]
        async with WSSession(client, f"token={bob.token}") as ws_b:
            await ws_b.recv()
            await ws_b.send(action="subscribe", channel=channel)
            await ws_b.recv_event("presence.joined")
            both = await ws_a.recv_event("presence.joined")
            assert {m["info"]["name"] for m in both["data"]["members"]} == {"Alice", "Bob"}
            await ws_a.send(action="members", channel=channel)
            assert len((await ws_a.recv_event("members"))["members"]) == 2
        left = await ws_a.recv_event("presence.left")  # Bob disconnected
        assert [m["info"]["name"] for m in left["data"]["members"]] == ["Alice"]
    # guests cannot join presence channels
    async with WSSession(client) as guest:
        await guest.recv()
        await guest.send(action="subscribe", channel=channel)
        assert (await guest.recv())["event"] == "subscription.denied"
    assert client.app.services_of(Realtime).hub.connection_count() == 0


async def test_ws_protocol_errors_and_ping(client: TestClient) -> None:
    async with WSSession(client) as ws:
        await ws.recv()
        await ws.send(action="ping")
        assert (await ws.recv())["event"] == "pong"
        await ws.send(action="dance")
        assert (await ws.recv())["event"] == "error"


async def test_closing_is_broadcast_to_public_channel(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller))["id"]
    await _bid(client, aid, alice, 1000)
    async with WSSession(client) as ws:
        await ws.recv()
        await ws.send(action="subscribe", channel="auctions")
        await ws.recv()
        (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
        frame = await ws.recv_event("auction.closed")
        assert frame["data"] == {"auction_id": aid, "winner_id": alice.id, "amount": 1000}


async def test_sse_feed_replays_bids_and_ends_on_close(client: TestClient) -> None:
    seller, alice, bob = [await signup(client, n) for n in ("Sally Seller", "Alice", "Bob")]
    aid = (await new_auction(client, seller))["id"]
    await _bid(client, aid, alice, 1000)
    await _bid(client, aid, bob, 1100)
    (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
    res = await client.get(f"/api/auctions/{aid}/feed")
    res.assert_ok()
    res.assert_header("Content-Type", "text/event-stream; charset=utf-8")
    body = res.text
    assert body.count("event: bid") == 2 and "event: closed" in body
    # Last-Event-ID resumes after the first bid
    resumed = await client.get(f"/api/auctions/{aid}/feed", headers={"Last-Event-ID": "1"})
    assert resumed.text.count("event: bid") == 1
    (await client.get("/api/auctions/999/feed")).assert_not_found()


async def test_relay_replays_rows_written_by_other_nodes(make_client) -> None:  # type: ignore[no-untyped-def]
    """A bid inserted by *another process* is invisible to the local listener; the relay finds it."""
    async with make_client() as c:
        await c.command().run("migrate")
        seller, alice = await signup(c, "Sally Seller"), await signup(c, "Alice")
        aid = (await new_auction(c, seller))["id"]
        relay = Relay()
        async with c.scope():
            assert await relay.poll() == 0  # primes the cursors
        async with WSSession(c) as ws:
            await ws.recv()
            await ws.send(action="subscribe", channel="auctions")
            await ws.recv()
            await c.app.db.table("bids").insert(
                {
                    "auction_id": aid,
                    "bidder_id": alice.id,
                    "amount": 777,
                    "created_at": c.app.clock.now(),
                }
            )
            async with c.scope():
                await relay.poll()
            frame = await ws.recv_event("bid.placed")
            assert frame["data"]["amount"] == 777
            # bids this node already broadcast are not duplicated
            # bids this node broadcast itself are not replayed a second time
            await _bid(c, aid, alice, 5000)
            assert (await ws.recv_event("bid.placed"))["data"]["amount"] == 5000
            async with c.scope():
                assert await relay.poll() == 0
            await ws.expect_silence()
