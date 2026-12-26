"""The Import & export page says what is wrong with an export before it is downloaded."""

from __future__ import annotations

import pytest
from pages_app import Browser, app_options, create_user, sign_in
from test_bundle_site import _add, _home, _image, _png

from karu_pages import PagesPackage, anyone, export_check
from karu_pages.media import media_disk, media_url, save_media_bytes


async def test_the_page_names_what_an_export_would_leave_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = PagesPackage(can_edit=anyone)
    async with Browser(app_options(package)) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        async with client.app.scope():
            kept = await save_media_bytes(filename="a.png", data=_png(1))
            gone = await save_media_bytes(filename="b.png", data=_png(2))
            urls = [media_url(kept.id), media_url(gone.id)]
            await _add(_home([_image(urls[0]), {**_image(urls[1]), "id": "img2"}]))

        page = await client.get("/builder/import")
        page.assert_ok()
        assert "An export of this site" not in page.text
        page = await client.get("/builder/import?check=1")
        assert (
            "No images are missing, and the export is within the limits of an import." in page.text
        )

        async with client.app.scope():
            await media_disk().delete(gone.storage_path)
        page = await client.get("/builder/import?check=1")
        assert urls[1] in page.text
        assert urls[0] not in page.text

        monkeypatch.setattr(export_check, "MAX_IMPORT_BYTES", 10)
        monkeypatch.setattr(export_check, "over_import_limits", lambda _: [("pages", 2, 1)])
        page = await client.get("/builder/import?check=1")
        assert "2 pages, but an import takes at most 1." in page.text
        assert "The bundle is larger than" in page.text
