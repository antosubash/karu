"""Names of collections and fields are shown in the reader's language."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in
from karu import Options
from karu.i18n import gettext_noop

from karu_content import Collection, ContentPackage, Field, anyone

_GERMAN = {
    "City guides": "Städteführer",
    "City guide": "Städteführung",
    "Where to go next": "Wohin als Nächstes",
    "Region": "Gegend",
    "Europe": "Europa",
    "Pick one": "Bitte wählen",
    "Town": "Ort",
    "Name a town": "Nenne einen Ort",
}

_GUIDES = Collection(
    slug="guides",
    label=gettext_noop("City guides"),
    singular=gettext_noop("City guide"),
    description=gettext_noop("Where to go next"),
    fields=(
        Field(
            "region",
            gettext_noop("Region"),
            kind="select",
            options=(("eu", gettext_noop("Europe")),),
        ),
        Field("town", gettext_noop("Town"), required=True, placeholder=gettext_noop("Name a town")),
    ),
)


def _app(locales: Path) -> Options:
    catalogue = locales / "de" / "LC_MESSAGES" / "messages.po"
    catalogue.parent.mkdir(parents=True)
    catalogue.write_text(
        'msgid ""\nmsgstr "Language: de\\nContent-Type: text/plain; charset=UTF-8\\n"\n'
        + "".join(f'\nmsgid "{text}"\nmsgstr "{german}"\n' for text, german in _GERMAN.items()),
        encoding="utf-8",
    )
    package = ContentPackage(can_edit=anyone, collections=(_GUIDES,), subscribe_throttle=None)
    return replace(
        app_options(package),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="Karu Test")),
        locales_path=str(locales),
    )


async def test_public_pages_and_feeds_show_translated_names(tmp_path: Path) -> None:
    german = {"accept-language": "de"}
    async with Browser(_app(tmp_path)) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        fields = {"field_region": "eu", "field_town": "Lisbon", "locale": "de"}
        await create_entry_via_studio(
            client, token, collection_slug="guides", title="Lissabon", extra=fields
        )

        listing = (await client.get("/guides", headers=german)).assert_ok()
        for text in ("Städteführer", "Wohin als Nächstes", "Gegend: Europa", "Ort: Lisbon"):
            listing.assert_see(text)
        listing.assert_dont_see("City guides")

        entry = (await client.get("/guides/lissabon?locale=de")).assert_ok()
        for text in ("Städteführer", "Gegend", "Europa"):
            entry.assert_see(text)

        # A feed is in its own language, so a reader's browser doesn't change what is kept.
        for path in ("/guides/rss.xml", "/guides/atom.xml"):
            english = await client.get(f"{path}?locale=en", headers=german)
            english.assert_ok().assert_see("<title>Karu Test — City guides</title>")
            translated = await client.get(f"{path}?locale=de")
            translated.assert_ok().assert_see("Städteführer</title>")


async def test_the_studio_shows_translated_names(tmp_path: Path) -> None:
    async with Browser(_app(tmp_path)) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        german = {"accept-language": "de"}

        index = (await client.get("/content-studio", headers=german)).assert_ok()
        index.assert_see("Städteführer").assert_see("Städteführung")
        form = await client.get("/content-studio/entries/new?collection=guides", headers=german)
        form.assert_ok()
        for text in ("Städteführer", "Gegend", "Europa", "Ort *", 'placeholder="Nenne einen Ort"'):
            form.assert_see(text)

        refused = await client.post(
            "/content-studio/entries",
            data={"_token": token, "collection_slug": "guides", "title": "Porto"},
            headers=german,
        )
        refused.assert_status(422).assert_see("Ort is required.")
