"""Feature tests for the sample form."""

from __future__ import annotations

from karu.testing import TestClient


async def test_form_post_needs_csrf_and_flashes(client: TestClient) -> None:
    rejected = await client.post(
        "/greetings",  # no CSRF token
        headers={"Accept": "text/html"},
    )
    rejected.assert_status(419)
    rejected.assert_inertia("Error").where("auth", {"user": None})
    (await client.get("/")).assert_ok()
    # Like Inertia's axios client: echo the XSRF-TOKEN cookie back as a header.
    token = client.cookies["XSRF-TOKEN"]
    posted = await client.post("/greetings", json={"name": "Ada"}, headers={"X-XSRF-TOKEN": token})
    posted.assert_status(303)
    after = await client.get("/")
    after.assert_inertia("Welcome").flash("status", "Hello Ada!")


async def test_the_form_needs_a_name(client: TestClient) -> None:
    with client.without_csrf():
        refused = await client.post("/greetings", json={"name": ""})
    refused.assert_status(422)
