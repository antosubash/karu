"""Writing an entry in several languages in the studio."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import sqlalchemy as sa
from content_app import Browser, app_options, create_user, sign_in
from karu import db
from karu.testing import MailFake

from karu_content import ContentEntry, NewsletterIssue, Subscriber


async def test_an_entry_gets_a_translation_under_the_same_address() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        form = {
            "_token": token,
            "collection_slug": "articles",
            "title": "Hello",
            "slug": "hello",
            "body_format": "markdown",
            "body_markdown": "Text",
            "action": "publish",
        }
        (await client.post("/content-studio/entries", data=form)).assert_status(303)
        async with client.app.scope(), db.session() as session:
            source = (await session.scalars(sa.select(ContentEntry))).one()
        assert source.locale == "en"

        start = f"/content-studio/entries/new?translation_of={source.id}"
        (await client.get(start)).assert_ok().assert_see("This translates")
        spanish = {**form, "title": "Hola", "locale": "ES", "translation_of": str(source.id)}
        (await client.post("/content-studio/entries", data=spanish)).assert_status(303)
        again = await client.post("/content-studio/entries", data=spanish)
        again.assert_status(422).assert_see("in this collection and language")
        wrong = await client.post("/content-studio/entries", data={**form, "locale": "e s!"})
        wrong.assert_status(422).assert_see("Enter a language code")

        edit = await client.get(f"/content-studio/entries/{source.id}/edit")
        edit.assert_see(">es</a>")
        (await client.get("/articles/hello")).assert_ok().assert_see('hreflang="es"')
        (await client.get("/articles/hello?locale=es")).assert_ok().assert_see("Hola")


async def test_an_issue_is_mailed_in_the_language_of_its_entry(tmp_path: Path) -> None:
    catalog = tmp_path / "es" / "LC_MESSAGES" / "messages.po"  # the app has Spanish
    catalog.parent.mkdir(parents=True)
    catalog.write_text('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n')
    options = replace(app_options(), locales_path=str(tmp_path))
    async with Browser(options) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope(), db.session() as session:
            session.add(Subscriber(email="reader@example.com", status="confirmed"))
            entry = ContentEntry(collection_slug="articles", title="Hola", slug="hola", locale="es")
            session.add(entry)
            await session.flush()
            entry_id = entry.id
        await client.post(f"/content-studio/entries/{entry_id}/issue", data={"_token": token})
        async with client.app.scope(), db.session() as session:
            issue = (await session.scalars(sa.select(NewsletterIssue))).one()
        assert "[Leer en línea]" in issue.body_markdown

        with MailFake(client.app.mail) as mail:
            await client.post(f"/content-studio/issues/{issue.id}/send", data={"_token": token})
            sent = mail.sent_messages()[0]
        assert "Cancelar suscripción" in (sent.html or "")
