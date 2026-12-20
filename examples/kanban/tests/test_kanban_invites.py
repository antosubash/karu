"""Signed invite URLs, mail fake, expiry via clock travel, intended-URL after login."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from kanban.mail import InviteMail
from kanban.testing import HTML, csrf_headers, kanban_client, login, make_board, make_user


def _path(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


async def _invite(client, board, email):
    with client.fake_mail() as mail:
        res = await client.post(
            f"/boards/{board.id}/invites",
            data={"email": email},
            headers={**HTML, **csrf_headers(client)},
        )
        res.assert_status(303)
        mail.assert_sent_times(InviteMail, 1)
        mail.assert_sent_to(email)
        (msg,) = mail.sent_messages()
    match = re.search(r"https?://\S+", msg.text or "")
    assert match is not None
    assert "Roadmap" in (msg.html or "") and "Accept the invitation" in (msg.html or "")
    return match.group(0)


async def test_invite_accept_flow_with_intended_redirect(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        owner = await make_user(client, "Owner")
        cy = await make_user(client, "Cy")
        board = await make_board(client, owner)
        await login(client, owner.email)
        url = await _invite(client, board, cy.email)
        assert "signature=" in url and "expires=" in url

        client.clear_cookies()
        anon = await client.get(_path(url), headers=HTML)
        anon.assert_redirect()
        assert anon.headers["location"] == "/login"
        done = await login(client, cy.email)  # redirect_intended brings Cy back to the invite
        assert "/invites/" in done.headers["location"]
        joined = await client.get(_path(url), headers=HTML)
        joined.assert_status(303)
        assert joined.headers["location"].endswith(f"/boards/{board.id}")
        (await client.get(f"/boards/{board.id}", headers=HTML)).assert_ok()
        role = await client.app.db.table("board_user").where("user_id", cy.id).first()
        assert role is not None and role["role"] == "member"
        # idempotent
        (await client.get(_path(url), headers=HTML)).assert_status(303)
        assert await client.app.db.table("board_user").where("board_id", board.id).count() == 2


async def test_invite_rejects_tampering_wrong_user_and_expiry(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        owner = await make_user(client, "Owner")
        cy = await make_user(client, "Cy")
        dee = await make_user(client, "Dee")
        board = await make_board(client, owner)
        await login(client, owner.email)
        url = await _invite(client, board, cy.email)
        # only owners may invite
        client.clear_cookies()
        await login(client, dee.email)
        (
            await client.post(
                f"/boards/{board.id}/invites",
                data={"email": "x@y.co"},
                headers={**HTML, **csrf_headers(client)},
            )
        ).assert_not_found()

        tampered = _path(url).replace(cy.email.replace("@", "%40"), dee.email.replace("@", "%40"))
        (await client.get(tampered, headers=HTML)).assert_forbidden()
        # valid signature, wrong logged-in user
        (await client.get(_path(url), headers=HTML)).assert_forbidden()

        client.clear_cookies()
        client.travel(timedelta(days=4))  # past the 3-day signature lifetime
        await login(client, cy.email)
        (await client.get(_path(url), headers=HTML)).assert_forbidden()


async def test_invite_validation(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        owner = await make_user(client, "Owner")
        board = await make_board(client, owner)
        await login(client, owner.email)
        bad = await client.post(
            f"/boards/{board.id}/invites",
            data={"email": "nope"},
            headers={**HTML, **csrf_headers(client)},
        )
        bad.assert_status(303).assert_validation_errors(["email"])
