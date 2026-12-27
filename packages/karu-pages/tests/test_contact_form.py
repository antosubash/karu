"""The public contact form: cacheable pages, kept input, the limit, the origin check and mail."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from karu.rate import Throttle
from karu.testing.mail import MailFake
from pages_app import Browser, app_options

from karu_pages import FormSubmission, Page, PagesPackage

SEND = "/pages/_forms/contact/hello?locale=en"
FILLED = {"name": "Ada", "email": "ada@example.com", "message": "Hi"}
_BLOCKS = [
    {
        "id": "contact",
        "type": "form",
        "props": {
            "success_message": "Received!",
            "submit_label": "Send",
            "fields": [
                {"name": "name", "label": "Name", "kind": "text", "required": True},
                {"name": "email", "label": "Email", "kind": "email", "required": True},
                {"name": "message", "label": "Message", "kind": "textarea", "required": True},
            ],
        },
    }
]


def _app(**options: Any) -> Browser:
    return Browser(app_options(PagesPackage(**options)))


async def _publish() -> None:
    async with db.session() as session:
        session.add(
            Page(
                title="Hello",
                slug="hello",
                status="published",
                blocks=_BLOCKS,
                published_blocks=_BLOCKS,
            )
        )


async def _stored(client: Browser) -> list[FormSubmission]:
    async with client.app.db.session(read_only=True) as session:
        return list((await session.scalars(sa.select(FormSubmission))).all())


async def test_a_page_with_a_form_sets_no_cookie_and_can_be_cached() -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        shown = await client.get("/pages/hello")
        shown.assert_ok().assert_see("Received!")
        assert "set-cookie" not in shown.headers
        assert shown.headers["cache-control"].startswith("public")
        assert 'name="_token"' not in shown.text


async def test_form_success_banner_is_accessible_via_status_live_region_and_css_target() -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        shown = await client.get("/pages/hello")
        shown.assert_ok()
        expected_tag = (
            'id="kp-sent-contact" class="kp-alert kp-alert-notice kp-form-sent"'
            ' role="status" aria-live="polite" tabindex="-1">'
        )
        assert expected_tag in shown.text
        assert "Received!" in shown.text


def test_form_success_banner_uses_css_display_none_until_target() -> None:
    css = (Path(__file__).resolve().parents[1] / "src/karu_pages/assets/pages.css").read_text(
        encoding="utf-8"
    )
    assert ".kp-form-sent { display: none; }" in css
    assert ".kp-form-sent:target { display: block; }" in css


async def test_a_refused_message_keeps_what_was_typed_and_marks_each_field() -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        typed = {"name": '"><script>x</script>', "email": "nope", "message": ""}
        refused = await client.post(SEND, data=typed)

        refused.assert_status(422)
        assert refused.headers["cache-control"] == "private, no-store"
        assert "<script>x" not in refused.text
        assert 'value="&#34;&gt;&lt;script&gt;x&lt;/script&gt;"' in refused.text
        assert 'value="nope"' in refused.text
        assert refused.text.count('aria-invalid="true"') == 2
        assert refused.text.count(" autofocus") == 1
        assert "Email must be a valid email address." in refused.text
        assert "Message is required." in refused.text
        # The page everyone else gets is untouched.
        assert "nope" not in (await client.get("/pages/hello")).text
        assert await _stored(client) == []


async def test_json_callers_get_an_error_for_each_field() -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        refused = await client.post(
            SEND, data={"name": "Ada"}, headers={"accept": "application/json"}
        )

        refused.assert_status(422)
        assert set(refused.json()["errors"]) == {"email", "message"}


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({}, True),
        ({"sec-fetch-site": "same-origin"}, True),
        ({"sec-fetch-site": "none"}, True),
        ({"sec-fetch-site": "same-site"}, False),
        ({"sec-fetch-site": "cross-site", "origin": "http://localhost"}, False),
        ({"origin": "http://localhost"}, True),
        ({"origin": "https://elsewhere.example"}, False),
        ({"origin": "null"}, False),
        ({"origin": "http://[broken"}, False),
    ],
)
async def test_another_website_cannot_send_the_form(headers: dict[str, str], allowed: bool) -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        answer = await client.post(SEND, data=FILLED, headers=headers)

        answer.assert_status(303 if allowed else 403)
        assert len(await _stored(client)) == int(allowed)


async def test_one_network_can_send_only_so_many_messages() -> None:
    limit = Throttle(2, 600, prefix="test-forms")
    async with _app(form_throttle=limit) as client, client.refresh_database():
        async with client.app.scope():
            await _publish()
        # Refused requests of other websites don't count.
        for _ in range(3):
            await client.post(SEND, data=FILLED, headers={"sec-fetch-site": "cross-site"})
        for _ in range(2):
            (await client.post(SEND, data=FILLED)).assert_status(303)

        limited = await client.post(SEND, data={**FILLED, "message": "Do not lose me"})
        limited.assert_status(429).assert_see("Do not lose me")
        assert "retry-after" in limited.headers
        json = await client.post(SEND, data=FILLED, headers={"accept": "application/json"})
        json.assert_status(429)
        assert len(await _stored(client)) == 2


async def test_the_limit_is_there_without_asking_and_can_be_turned_off() -> None:
    for options, last in (({}, 429), ({"form_throttle": None}, 303)):
        async with _app(**options) as client, client.refresh_database():
            async with client.app.scope():
                await _publish()
            for _ in range(10):
                (await client.post(SEND, data=FILLED)).assert_status(303)
            (await client.post(SEND, data=FILLED)).assert_status(last)


async def test_the_owner_is_mailed_what_was_sent_as_plain_text() -> None:
    async with _app(form_notify="owner@example.com") as client, client.refresh_database():
        async with client.app.scope():
            await _publish()
        with MailFake(client.app.mail) as mail:
            hostile = {**FILLED, "name": "Eve\r\nBcc: x@example.com <b>bold</b>"}
            (await client.post(SEND, data=hostile)).assert_status(303)
            await client.app.wait_background()

            (message,) = mail.queued_messages()

        assert [to.email for to in message.to] == ["owner@example.com"]
        assert message.subject == "New message from the page /hello"
        assert message.html is None
        assert message.bcc == ()
        assert "<b>bold</b>" in (message.text or "")


async def test_nobody_is_mailed_unless_asked() -> None:
    async with _app() as client, client.refresh_database():
        async with client.app.scope():
            await _publish()
        with MailFake(client.app.mail) as mail:
            await client.post(SEND, data=FILLED)
            await client.app.wait_background()
            mail.assert_nothing_outgoing()


def test_an_address_that_is_none_is_refused_at_startup() -> None:
    with pytest.raises(Exception, match="form_notify"):
        Browser(app_options(PagesPackage(form_notify="not an address")))


async def test_the_apps_own_address_is_accepted_behind_a_proxy() -> None:
    """A proxy can reach the app under another host than the one visitors see."""
    options = app_options(PagesPackage(), APP_URL="https://shop.example.com")
    async with Browser(options) as client, client.refresh_database():
        async with client.app.scope():
            await _publish()

        headers = {"origin": "https://shop.example.com"}
        (await client.post(SEND, data=FILLED, headers=headers)).assert_status(303)


async def test_the_cached_page_is_in_one_language_whoever_asked_first(tmp_path: Path) -> None:
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    thanks = 'msgid "Thanks! Your message has been received."\nmsgstr "Danke!"\n'
    for name, catalog in (("es", header), ("de", header + thanks)):
        folder = tmp_path / name / "LC_MESSAGES"
        folder.mkdir(parents=True)
        (folder / "messages.po").write_text(catalog, encoding="utf-8")
    blocks = [{"id": "contact", "type": "form", "props": {"success_message": "", "fields": []}}]
    options = app_options(PagesPackage(), APP_LOCALE="es")
    options = replace(options, locales_path=str(tmp_path))
    async with Browser(options) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            session.add(Page(title="Hello", slug="hello", status="published", blocks=blocks))

        # The app has no English for the page: the German visitor must not decide.
        answer = await client.get("/pages/hello?locale=en", headers={"accept-language": "de"})

        answer.assert_ok()
        assert "Danke!" not in answer.text


async def test_an_arabic_page_refuses_a_message_in_arabic(tmp_path: Path) -> None:
    # The app offers Arabic; the texts themselves are the package's.
    folder = tmp_path / "ar" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
    (folder / "messages.po").write_text(header, encoding="utf-8")
    options = replace(app_options(), locales_path=str(tmp_path))
    async with Browser(options) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            session.add(
                Page(
                    title="Hello",
                    slug="hello",
                    locale="ar",
                    status="published",
                    blocks=_BLOCKS,
                    published_blocks=_BLOCKS,
                )
            )

        refused = await client.post("/pages/_forms/contact/hello?locale=ar", data={})

        refused.assert_status(422)
        assert "حقل «Email» مطلوب." in refused.text


async def test_select_field_choices_and_fallback_validation() -> None:
    blocks = [
        {
            "id": "pitch",
            "type": "form",
            "props": {
                "fields": [
                    {
                        "name": "topic",
                        "label": "Topic",
                        "kind": "select",
                        "options": "Architecture، Performance",
                        "required": True,
                    },
                    {
                        "name": "empty_sel",
                        "label": "Empty",
                        "kind": "select",
                        "options": "",
                        "required": True,
                    },
                ]
            },
        },
        {
            "id": "fallback",
            "type": "form",
            "props": {
                "fields": [
                    {"name": "bad", "label": "Bad", "kind": "unknown-kind", "required": True}
                ]
            },
        },
    ]
    async with _app() as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            page = Page(title="Pitch", slug="pitch", status="published", blocks=blocks)
            page.published_title = page.title
            page.published_blocks = blocks
            session.add(page)

        rendered = await client.get("/pages/pitch")
        rendered.assert_ok()
        assert "<select" in rendered.text
        # The dropdown with choices and the three fields of the other form, not the empty one.
        assert rendered.text.count('<span aria-hidden="true">*</span>') == 1 + 3
        assert '<option value="Architecture" >Architecture</option>' in rendered.text

        # Rejects invalid choice and rejects non-empty value when select has no choices
        (
            await client.post("/pages/_forms/pitch/pitch", data={"topic": "Bogus"})
        ).assert_unprocessable()
        (
            await client.post(
                "/pages/_forms/pitch/pitch",
                data={"topic": "Performance", "empty_sel": "anything"},
            )
        ).assert_unprocessable()

        # Accepts valid choice with empty optional select
        (
            await client.post(
                "/pages/_forms/pitch/pitch",
                data={"topic": "Performance", "empty_sel": ""},
            )
        ).assert_status(303)

        # Fallback form validates against the same default fields that were rendered
        (
            await client.post(
                "/pages/_forms/fallback/pitch",
                data={"name": "Ada", "email": "ada@example.com", "message": "Hi"},
            )
        ).assert_status(303)


async def test_a_form_without_stored_fields_takes_the_ones_it_shows() -> None:
    blocks = [{"id": "bare", "type": "form", "props": {}}]
    async with _app() as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            page = Page(title="Bare", slug="bare", status="published", blocks=blocks)
            page.published_title = page.title
            page.published_blocks = blocks
            session.add(page)

        (await client.get("/pages/bare")).assert_ok().assert_see('name="email"')
        (await client.post("/pages/_forms/bare/bare", data={})).assert_unprocessable()
        (await client.post("/pages/_forms/bare/bare", data=FILLED)).assert_status(303)
        async with client.app.scope():
            assert [sent.data for sent in await _stored(client)] == [FILLED]


async def test_the_default_fields_are_named_in_the_language_of_the_page(tmp_path: Path) -> None:
    folder = tmp_path / "ar" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
    (folder / "messages.po").write_text(header, encoding="utf-8")
    options = replace(app_options(), locales_path=str(tmp_path))
    partial = {"id": "part", "type": "form", "props": {"fields": [{"name": "email"}]}}
    blocks = [{"id": "bare", "type": "form", "props": {}}, partial]
    async with Browser(options) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            page = Page(title="Bare", slug="bare", locale="ar", status="published", blocks=blocks)
            page.published_blocks = blocks
            session.add(page)

        shown = await client.get("/pages/bare?locale=ar")
        refused = await client.post("/pages/_forms/bare/bare?locale=ar", data={})

        shown.assert_ok().assert_see("البريد الإلكتروني")
        refused.assert_status(422)
        assert "حقل «البريد الإلكتروني» مطلوب." in refused.text
        # A stored field without a label gets the default one, in Arabic too.
        assert "Field" not in shown.text
