"""An app links to entries in a reader's language, and Arabic tags keep their sign."""

from __future__ import annotations

import pytest
from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in

from karu_content import entry_url


async def test_a_path_to_an_entry_names_its_language() -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        assert entry_url("articles", "lisbon") == "/articles/lisbon"
        assert entry_url("articles", "lisbon", locale="en") == "/articles/lisbon"
        assert entry_url("articles", "lisbon", locale="ar") == "/articles/lisbon?locale=ar"
        with pytest.raises(ValueError, match="not a content collection"):
            entry_url("recipes", "lisbon")


async def test_a_tag_keeps_its_sign_in_front_in_any_direction() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        await create_entry_via_studio(client, token, title="Tagged", slug="t", tags="europe")
        for path in ("/articles", "/articles/t", "/articles?tag=europe"):
            (await client.get(path)).assert_ok().assert_see("<bdi>#europe</bdi>")
