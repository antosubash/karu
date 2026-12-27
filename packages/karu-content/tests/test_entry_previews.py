"""An editor sees a draft as readers will, and nobody else does."""

from __future__ import annotations

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in


async def test_only_an_editor_can_preview_a_draft() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, title="Secret plan", publish=False)
        preview = f"/content-studio/entries/{entry_id}/preview"

        shown = (await client.get(preview)).assert_ok()
        shown.assert_see("Secret plan").assert_see("Not published yet").assert_see("noindex")
        shown.assert_dont_see('rel="canonical"').assert_dont_see("kc-newsletter-box")
        assert shown.headers["x-robots-tag"] == "noindex"
        assert "no-store" in shown.headers["cache-control"]
        (await client.get("/articles/secret-plan")).assert_status(404)
        (await client.get("/content-studio/entries/999/preview")).assert_status(404)

        async with Browser(client.app) as stranger:
            refused = await stranger.get(preview)
            refused.assert_redirect("/content-studio/login")


async def test_preview_saves_the_form_first() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, title="Draft", publish=False)
        (await client.get(f"/content-studio/entries/{entry_id}/edit")).assert_see('value="preview"')

        response = await client.post(
            f"/content-studio/entries/{entry_id}",
            data={"_token": token, "title": "Changed", "slug": "draft", "action": "preview"},
        )
        response.assert_redirect(f"/content-studio/entries/{entry_id}/preview")
        (await client.get(f"/content-studio/entries/{entry_id}/preview")).assert_see("Changed")
