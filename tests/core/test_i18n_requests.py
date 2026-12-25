"""The language of requests, templates, validation, pages, jobs and messages."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from po_files import HEADER, pair, write_po
from pydantic import BaseModel, Field

from app.bootstrap import STARTER_ROOT, create_options
from karu import App, Options, Registrar, Routes, inertia, notification
from karu._internal.errors import model_not_found
from karu._internal.scope import after_commit
from karu.config import Config, read_testing_env
from karu.crypt import generate_key
from karu.i18n import (
    SetLocale,
    current_locale,
    gettext,
    gettext_noop,
    ngettext,
    npgettext,
    pgettext,
    preferred_locale,
    remember_locale,
    set_locale,
    text_direction,
    use_locale,
)
from karu.i18n._pydantic import translate_pydantic
from karu.inertia import InertiaMiddleware
from karu.mail import Email, MemoryTransport
from karu.mail.auth_emails import make_password_reset_sender
from karu.notification import Notification, ShouldQueue
from karu.queue import MemoryDriver, Worker, job
from karu.queue.contracts import JobEnvelope
from karu.queue.worker import execute_envelope
from karu.routing import Router
from karu.session import StartSession
from karu.storage import MemoryDisk, mount_storage_routes
from karu.testing import TestClient
from karu.validation import Contains, FieldRule, ValidationError, validate
from karu.validation import field as rule_for
from karu.web import (
    NotFoundError,
    Request,
    Response,
    file,
    json_response,
    public_asset_handler,
    stream,
)
from karu.workflow import Workflow

SPANISH = (
    pair("Hello {name}", "Hola {name}")
    + pair("Hi", "Hola")
    + 'msgid "{n} note"\nmsgid_plural "{n} notes"\nmsgstr[0] "{n} nota"\nmsgstr[1] "{n} notas"\n\n'
    + 'msgctxt "door"\nmsgid "Open"\nmsgstr "Abierta"\n\n'
    + 'msgctxt "file"\nmsgid "{n} open"\nmsgid_plural "{n} open"\n'
    + 'msgstr[0] "{n} abierto"\nmsgstr[1] "{n} abiertos"\n'
)
FRAMEWORK = (
    pair("The {field} field is required.", "El campo {field} es obligatorio.")
    + pair("The {field} field: {message}", "{field}: {message}")
    + pair("Input should be greater than {gt}", "Debe ser mayor que {gt}")
    + 'msgid "String should have at least {min_length} character"\n'
    + 'msgid_plural "String should have at least {min_length} characters"\n'
    + 'msgstr[0] "Al menos {min_length} carácter"\nmsgstr[1] "Al menos {min_length} caracteres"\n\n'
    + pair("The {field} must contain {values}.", "{field} debe contener {values}.")
    + pair("Not Found", "No encontrado")
    + pair("{model} not found.", "{model}: no encontrado.")
    + pair("Input should be {expected}", "Debe ser {expected}")
    + pair("{choices} or {last}", "{choices} o {last}")
    + pair("URL scheme should be {expected_schemes}", "Debe empezar por {expected_schemes}")
    + pair("Input should be an object", "Debe ser un objeto")
    + pair("Input should be a valid duration, {error}", "Duración no válida: {error}")
    + pair("Reset Password", "Restablecer contraseña")
)
STATUS = gettext_noop("Hi")


@dataclass
class _Person:
    id: int = 1
    email: str = "ana@example.test"
    preferred_locale: str | None = None


class Signup(BaseModel):
    name: Annotated[str, Field(min_length=3)]
    age: Annotated[int, Field(gt=17)]
    code: str = "a"

    @classmethod
    def rules(cls) -> list[FieldRule]:
        return [rule_for("code", Contains("a"))]

    @classmethod
    def labels(cls) -> dict[str, str]:
        return {"code": gettext("Hi")}


async def _state(request: Request) -> Response:
    del request
    return json_response({"locale": current_locale(), "text": gettext("Hello {name}", name="Ana")})


async def _choose(request: Request) -> Response:
    remember_locale(request, request.query_params["to"])
    return json_response({"locale": current_locale()})


async def _signup(request: Request) -> Response:
    await request.validate(Signup)
    return json_response({})


async def _missing(request: Request) -> Response:
    del request
    raise NotFoundError()


async def _broken(request: Request) -> Response:
    del request
    raise RuntimeError("oops")


async def _no_model(request: Request) -> Response:
    del request
    raise model_not_found(_Person)


async def _terms(request: Request) -> Response:
    del request
    return file(__file__)


async def _reworded(request: Request) -> Response:
    try:
        return await _no_model(request)
    except NotFoundError as exc:
        exc.detail = "No such order"
        raise


async def _page(request: Request) -> Response:
    return await inertia.render("Home", {}, request=request)


async def _stream(request: Request) -> Response:
    del request

    async def chunks() -> AsyncGenerator[str]:
        await asyncio.sleep(0)
        yield gettext("Hi")

    return stream(chunks())


def _routes(router: Router, cfg: Config) -> None:
    del cfg

    def pages(group: Router) -> None:
        group.get("/state", _state)
        group.get("/choose", _choose)
        group.post("/signup", _signup)
        group.get("/missing", _missing)
        group.get("/broken", _broken)
        group.get("/no-model", _no_model)
        group.get("/reworded", _reworded)
        group.get("/page", _page)
        group.get("/stream", _stream)

    router.middleware(StartSession(), InertiaMiddleware(), SetLocale()).group(pages)


@pytest.fixture
def options(tmp_path: Path) -> Options:
    locales, views = tmp_path / "locales", tmp_path / "views"
    domains = {"messages": SPANISH, "karu": FRAMEWORK, "frontend": pair("Save", "Guardar")}
    for domain, body in domains.items():
        write_po(locales, "es", body, domain)
    views.mkdir()
    (views / "app.html").write_text('<html lang="{{ locale() }}">{{ inertia_body }}</html>')
    (views / "note.txt").write_text(
        '{{ _("Hello {name}", name=who) }} {{ ngettext("{n} note", "{n} notes", 2) }}'
    )
    (views / "note.html").write_text('<b>{{ _("Hello {name}", name=who) }}</b>')
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "SESSION_SECURE_COOKIE": "false",
            "MAIL_MAILER": "memory",
            "QUEUE_DRIVER": "memory",
        }
    )
    return Options(
        env=env, locales_path=str(locales), views_path=str(views), routes=Routes(web=_routes)
    )


@pytest.fixture
async def client(options: Options) -> AsyncGenerator[TestClient]:
    async with TestClient(options) as test_client:
        yield test_client


ES = {"Accept-Language": "es-MX,es;q=0.9,en;q=0.5"}


async def test_the_browser_chooses_until_the_visitor_does(client: TestClient) -> None:
    english = await client.get("/state")
    english.assert_json({"locale": "en", "text": "Hello Ana"})
    spanish = await client.get("/state", headers=ES)
    spanish.assert_json({"locale": "es", "text": "Hola Ana"})
    assert {"cookie", "accept-language"} <= set(spanish.headers["vary"].lower().split(", "))

    (await client.get("/choose?to=en")).assert_json({"locale": "en"})
    remembered = await client.get("/state", headers=ES)
    remembered.assert_json({"locale": "en", "text": "Hello Ana"})
    assert {"cookie", "accept-language"} <= set(remembered.headers["vary"].lower().split(", "))


async def test_concurrent_requests_keep_their_own_language(client: TestClient) -> None:
    headers = [ES if n % 2 else {} for n in range(20)]
    responses = await asyncio.gather(*(client.get("/state", headers=h) for h in headers))
    assert [r.json()["locale"] for r in responses] == ["es" if h else "en" for h in headers]


async def test_a_stream_keeps_the_language_of_its_request(client: TestClient) -> None:
    assert (await client.get("/stream", headers=ES)).text == "Hola"


async def test_validation_messages_are_translated(client: TestClient) -> None:
    body = {"name": "x", "age": 3}
    headers = {**ES, "Accept": "application/json"}
    errors = (await client.post("/signup", json=body, headers=headers)).json()["errors"]
    assert errors["name"] == ["name: Al menos 3 caracteres"]
    assert errors["age"] == ["age: Debe ser mayor que 17"]
    wrong_code = {"name": "Ana", "age": 30, "code": "b"}
    errors = (await client.post("/signup", json=wrong_code, headers=headers)).json()["errors"]
    assert errors["code"] == ["Hola debe contener a."]
    missing = (await client.post("/signup", json={}, headers=headers)).json()["errors"]
    assert missing["name"] == ["El campo name es obligatorio."]
    blank = {"name": None, "age": None}
    empty = (await client.post("/signup", json=blank, headers=headers)).json()["errors"]
    assert empty["age"] == ["El campo age es obligatorio."]
    plain = (await client.post("/signup", json=body, headers={"Accept": "application/json"})).json()
    assert plain["errors"]["name"] == ["The name field: String should have at least 3 characters"]


async def test_error_details_are_translated(client: TestClient) -> None:
    headers = {**ES, "Accept": "application/json"}
    found = await client.get("/missing", headers=headers)
    assert found.status_code == 404
    assert "No encontrado" in found.text
    assert (await client.get("/no-model", headers=headers)).json()["message"] == (
        "_Person: no encontrado."
    )
    assert (await client.get("/reworded", headers=headers)).json()["message"] == "No such order"


async def test_errors_vary_on_the_language_too(client: TestClient) -> None:
    for path in ("/missing", "/broken"):
        response = await client.get(path, headers=ES)
        assert response.status_code >= 400
        assert "accept-language" in response.headers["vary"].lower()


async def test_assets_are_the_same_in_every_language(options: Options, tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "app.css").write_text("p {}")
    disk = MemoryDisk(public=True)

    class Ui:
        name = "ui"

        def register(self, r: Registrar) -> None:
            r.vendor_assets("ui", tmp_path / "ui")

    def routes(router: Router) -> None:
        assets = public_asset_handler(tmp_path / "ui", allow_prefixes=None)
        router.get("/assets/{path:path}", assets)
        mount_storage_routes(router, disk)
        router.get("/terms", _terms)

    opts = dataclasses.replace(
        options,
        packages=[Ui()],
        routes=Routes(bare=routes),
        middleware=lambda stacks: stacks.global_.append(SetLocale()),
    )
    async with TestClient(opts) as client:
        await disk.put("logo.txt", b"Karu")
        for path in ("/assets/app.css", "/vendor/ui/app.css"):
            asset = await client.get(path, headers=ES)
            assert (path, asset.status_code, asset.headers.get("vary")) == (path, 200, None)
        # A handler may pick a file by language, and a stored file can be behind a login.
        for path in ("/terms", "/storage/logo.txt"):
            stored = await client.get(path, headers=ES)
            assert (path, stored.status_code) == (path, 200)
            assert {"cookie", "accept-language"} <= set(stored.headers["vary"].lower().split(", "))


async def test_pages_receive_the_catalog_once_per_language(client: TestClient) -> None:
    first = await client.get("/page", headers=ES)
    assert '<html lang="es">' in first.text
    page = first.inertia_page()
    assert page["props"]["i18n"]["locale"] == "es"
    assert page["props"]["i18n"]["locales"] == ["en", "es"]
    assert page["props"]["i18n"]["catalogs"][0]["messages"] == {"Save": "Guardar"}

    (key,) = page["onceProps"]
    visit = {"X-Inertia": "true", "X-Inertia-Version": page["version"] or ""}
    seen = {**visit, "X-Inertia-Except-Once-Props": key}
    again = await client.get("/page", headers={**ES, **seen})
    assert "i18n" not in again.json()["props"]
    switched = await client.get("/page", headers=seen)
    assert switched.json()["props"]["i18n"]["locale"] == "en"


async def test_a_right_to_left_language_reaches_the_template_and_the_page(
    options: Options, tmp_path: Path
) -> None:
    (tmp_path / "views" / "app.html").write_text(
        '<html lang="{{ locale() }}" dir="{{ text_direction() }}">{{ inertia_body }}</html>'
    )
    write_po(tmp_path / "locales", "ar", pair("Save", "\u062d\u0641\u0638"), "frontend")
    async with TestClient(options) as client:
        arabic = await client.get("/page", headers={"Accept-Language": "ar"})
    assert '<html lang="ar" dir="rtl">' in arabic.text
    assert arabic.inertia_page()["props"]["i18n"]["dir"] == "rtl"


async def test_an_app_without_locales_shares_no_prop(options: Options) -> None:
    async with TestClient(dataclasses.replace(options, locales_path=None)) as client:
        assert "i18n" not in (await client.get("/page")).inertia_page()["props"]


async def test_functions_plurals_and_contexts(options: Options) -> None:
    async with App(options) as app, app.scope():
        assert current_locale() == "en"
        assert ngettext("{n} note", "{n} notes", 1) == "1 note"
        set_locale("es-AR")
        assert current_locale() == "es"
        assert [ngettext("{n} note", "{n} notes", n) for n in (1, 2)] == ["1 nota", "2 notas"]
        assert pgettext("door", "Open") == "Abierta"
        assert npgettext("file", "{n} open", "{n} open", 2) == "2 abiertos"
        assert gettext(STATUS) == "Hola"
        assert gettext("Not translated {x}") == "Not translated {x}"
        assert gettext("") == ""
        assert gettext("Hello {name}", name="{name.__class__}") == "Hola {name.__class__}"
        with pytest.raises(ValueError, match="Unsupported locale"):
            set_locale("de")


async def test_set_locale_works_inside_use_locale(options: Options) -> None:
    async with App(options) as app, app.scope():
        with use_locale("es"):
            set_locale("en")
            assert current_locale() == "en"
        assert current_locale() == "en"


async def test_use_locale_does_not_leak_into_sibling_tasks(options: Options) -> None:
    async with App(options) as app, app.scope():
        inside, checked = asyncio.Event(), asyncio.Event()

        async def spanish() -> str:
            with use_locale("es"):
                inside.set()
                await checked.wait()
                return gettext("Hi")

        async def other() -> str:
            await inside.wait()
            text = gettext("Hi")
            checked.set()
            return text

        assert await asyncio.gather(spanish(), other()) == ["Hola", "Hi"]
        with use_locale("es"), use_locale(None), use_locale("de"):
            assert current_locale() == "es"
        assert current_locale() == "en"


async def test_templates_translate_and_escape(options: Options) -> None:
    async with App(options) as app, app.scope():
        set_locale("es")
        assert app.views.render("note.txt", {"who": "Ana"}) == "Hola Ana 2 notas"
        assert app.views.render("note.html", {"who": "<i>"}) == "<b>Hola &lt;i&gt;</b>"


async def test_background_work_keeps_the_language(options: Options) -> None:
    seen: list[str] = []

    async def later() -> None:
        seen.append(gettext("Hi"))

    async with App(options) as app:
        async with app.scope():
            set_locale("es")
            app.background(later)
        await app.wait_background()
    assert seen == ["Hola"]


SEEN: list[str] = []


@job(name="i18n.greet")
@dataclass
class _Greet:
    async def handle(self) -> None:
        SEEN.append(gettext("Hi"))


async def test_jobs_run_in_the_language_they_were_queued_in(options: Options) -> None:
    SEEN.clear()
    driver = MemoryDriver()
    opts = dataclasses.replace(options, jobs=[_Greet], queue_connections={"memory": driver})
    async with App(opts) as app:
        async with app.scope():
            await app.queue.dispatch(_Greet())
            with use_locale("es"):
                await app.queue.dispatch(_Greet())
        await Worker(app.queue, stop_when_empty=True).run()
    assert SEEN == ["Hi", "Hola"]


async def test_a_job_in_a_language_the_app_dropped_uses_the_default(options: Options) -> None:
    SEEN.clear()
    opts = dataclasses.replace(options, jobs=[_Greet])
    async with App(opts) as app:
        envelope = JobEnvelope(id="1", job_name="i18n.greet", payload={}, locale="fr")
        await execute_envelope(app.queue, envelope)
        await execute_envelope(app.queue, dataclasses.replace(envelope, locale="es-MX"))
    assert SEEN == ["Hi", "Hola"]


async def test_work_after_commit_keeps_the_language_of_its_block(options: Options) -> None:
    seen: list[str] = []

    async def later() -> None:
        await asyncio.sleep(0)
        seen.append(gettext("Hi"))

    async with App(options) as app, app.scope(), app.db.transaction():
        with use_locale("es"):
            after_commit(later)
            after_commit(lambda: seen.append(gettext("Hi")))
        after_commit(lambda: seen.append(gettext("Hi")))
    assert seen == ["Hola", "Hola", "Hi"]


class _Greeter(Workflow):
    async def run(self, ctx: Any, payload: Any) -> str:
        del payload
        await ctx.wait_for_signal("go")
        SEEN.append(gettext("Hi"))
        return "done"


async def test_a_workflow_does_not_take_the_language_of_who_resumes_it(options: Options) -> None:
    SEEN.clear()
    opts = dataclasses.replace(options, workflows=[_Greeter])
    async with App(opts) as app:
        async with app.scope():
            set_locale("es")
            run_id = await app.workflows.start(_Greeter)
        await Worker(app.queue, stop_when_empty=True).run()
        async with app.scope():
            set_locale("es")
            await app.workflows.signal(run_id, "go")
        await Worker(app.queue, stop_when_empty=True).run()
    assert SEEN == ["Hi"]


@dataclass
class _Greeting(Notification):
    sent_in: list[str] = field(default_factory=list)

    def via(self, notifiable: Any) -> list[str]:
        del notifiable
        return ["mail"]

    def to_mail(self, notifiable: Any) -> Any:
        return Email().subject(gettext("Hi")).to(notifiable.email).text("...")


class _QueuedGreeting(_Greeting, ShouldQueue):
    pass


async def test_notifications_use_each_recipients_language(options: Options) -> None:
    transport = MemoryTransport()
    opts = dataclasses.replace(options, mailers={"memory": transport})
    people = [_Person(preferred_locale="es"), _Person(preferred_locale=None)]
    async with App(opts) as app, app.scope():
        await notification.send(people, _Greeting())
        assert [m.subject for m in transport.messages] == ["Hola", "Hi"]
        assert current_locale() == "en"
        with use_locale("es"):
            await notification.send_now(_Person(preferred_locale="en"), _Greeting())
        assert transport.messages[-1].subject == "Hi"

        # A queued message is written when it is sent, not when a worker delivers it.
        await notification.send(_Person(preferred_locale="es"), _QueuedGreeting())
        assert len(transport.messages) == 3
        await Worker(app.queue, stop_when_empty=True).run()
        assert transport.messages[-1].subject == "Hola"


async def test_auth_emails_use_the_users_language(options: Options) -> None:
    transport = MemoryTransport()
    opts = dataclasses.replace(options, mailers={"memory": transport})
    async with App(opts) as app, app.scope():
        send = make_password_reset_sender(app.mail)
        await send(_Person(preferred_locale="es"), "tok", "https://app.test/reset")
        await send(_Person(), "tok", "https://app.test/reset")
    assert [m.subject for m in transport.messages] == ["Restablecer contraseña", "Reset Password"]


@pytest.mark.parametrize(
    ("locale", "direction"),
    [
        ("en", "ltr"),
        ("ar", "rtl"),
        ("he_IL", "rtl"),
        ("fa-IR", "rtl"),
        ("pa-Arab", "rtl"),
        ("pa_IN", "ltr"),
        ("az-Latn", "ltr"),
        ("ku-Latn", "ltr"),
        ("ar.UTF-8", "rtl"),
        ("ar-u-nu-latn", "rtl"),
        ("pa_PK", "rtl"),
        ("ks", "rtl"),
        ("ks_IN@devanagari", "ltr"),
        ("ar_EG.UTF-8@latin", "ltr"),
    ],
)
def test_text_direction_follows_the_script_then_the_language(locale: str, direction: str) -> None:
    assert text_direction(locale) == direction


def test_preferred_locale_reads_attributes_methods_and_mappings() -> None:
    class WithMethod:
        def preferred_locale(self) -> str:
            return "es"

    assert preferred_locale(WithMethod()) == "es"
    assert preferred_locale({"preferred_locale": "fr"}) == "fr"
    assert preferred_locale(_Person(preferred_locale=" ")) is None
    assert preferred_locale(None) is None


async def test_a_package_brings_translations_the_app_can_override(
    options: Options, tmp_path: Path
) -> None:
    write_po(tmp_path / "package", "es", pair("Invoice", "Factura") + pair("Hi", "Paquete"))

    class Billing:
        name = "billing"

        def register(self, r: Registrar) -> None:
            r.translations(tmp_path / "package")

    opts = dataclasses.replace(options, packages=[Billing()])
    async with App(opts) as app, app.scope():
        set_locale("es")
        assert [gettext("Invoice"), gettext("Hi")] == ["Factura", "Hola"]


async def test_a_count_pydantic_leaves_out_is_not_shown_as_none(options: Options) -> None:
    path = Path(str(options.locales_path)) / "es" / "LC_MESSAGES" / "karu.po"
    text = (
        "{field_type} should have at most {max_length} item%s after validation, not {actual_length}"
    )
    path.write_text(
        HEADER
        + pair("more", "más")
        + pair("The {field} field: {message}", "{field}: {message}")
        + f'msgid "{text % ""}"\nmsgid_plural "{text % "s"}"\n'
        + 'msgstr[0] "Máximo {max_length}, no {actual_length}"\n'
        + 'msgstr[1] "Máximo {max_length}, no {actual_length}"\n',
        encoding="utf-8",
    )

    class Tagged(BaseModel):
        tags: Annotated[set[str], Field(max_length=2)]

    async with App(options) as app, app.scope():
        set_locale("es")
        with pytest.raises(ValidationError) as caught:
            await validate(Tagged, {"tags": ["a", "b", "c"]})
    assert caught.value.errors == {"tags": ["tags: Máximo 2, no más"]}


async def test_the_starter_translates_errors_outside_its_handlers(tmp_path: Path) -> None:
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'starter.db'}",
            "SESSION_SECURE_COOKIE": "false",
        },
        root=STARTER_ROOT,
    )
    async with TestClient(create_options(env)) as client:
        missing = await client.get("/nope", headers=ES)
        assert missing.inertia_page()["props"]["message"] == "Página no encontrada."
        json_headers = {**ES, "Accept": "application/json"}
        for method, path, message in (
            ("GET", "/api/nope", "No encontrado"),
            ("POST", "/nope", "No encontrado"),
            ("DELETE", "/api/ping", "Método no permitido"),
        ):
            response = await client.request(method, path, headers=json_headers)
            assert response.json()["message"] == message
            assert "cookie" in response.headers["vary"].lower()
        invalid = await client.post("/api/notes", json={"title": ""}, headers=json_headers)
        assert invalid.json()["errors"]["title"] == ["El título es obligatorio."]
        await client.get("/", headers=ES)
        expired = await client.post("/notes", headers={**ES, **client.inertia_headers()})
        assert expired.status_code == 419
        assert (
            expired.inertia_page()["props"]["message"]
            == "Esta página ha caducado. Vuelve a intentarlo."
        )
        back_redirect = await client.post(
            "/notes",
            headers={**ES, **client.inertia_headers(), "Referer": "http://localhost/notes"},
            follow_redirects=False,
        )
        assert back_redirect.status_code == 303
        assert back_redirect.headers.get("x-csrf-error") == "token-mismatch"
        await client.app.migrator().run()
        back = await client.get("/notes", headers={**ES, **client.inertia_headers()})
        assert (
            back.inertia_page()["flash"]["error"] == "Esta página ha caducado. Vuelve a intentarlo."
        )
        assert back.inertia_page()["props"]["errors"] == {
            "_csrf": ["Esta página ha caducado. Vuelve a intentarlo."]
        }


class _Address(BaseModel):
    street: str


class _Order(BaseModel):
    size: Literal["s", "m", "l"]
    address: _Address
    wait: timedelta


async def test_choices_objects_and_json_wording_are_translated(options: Options) -> None:
    async with App(options) as app, app.scope():
        set_locale("es")
        with pytest.raises(ValidationError) as caught:
            await validate(_Order, {"size": "x", "address": 1, "wait": "1 xyz"})
        assert caught.value.errors["size"] == ["size: Debe ser 's', 'm' o 'l'"]
        json_errors = {
            "model_type": "Input should be an object",
            "time_delta_parsing": "Input should be a valid duration, bad",
        }
        translated = [
            translate_pydantic(kind, {"error": "bad", "class_name": "A"}, text)
            for kind, text in json_errors.items()
        ]
        assert translated == ["Debe ser un objeto", "Duración no válida: bad"]
        # A custom error that reuses one of Pydantic's types keeps its braces.
        assert translate_pydantic("greater_than", {"gt": 1}, "Above {gt}") == "Above {gt}"
        choices = {
            "'a or b'": "'a or b'",  # One choice that only looks like two.
            "'x' or None": "'x' o None",
            "True or False": "True o False",
            "1, 1.5 or -1": "1, 1.5 o -1",
            "'a', \"it's\" or \"b's\"": "'a', \"it's\" o \"b's\"",
        }
        for english, spanish in choices.items():
            text = f"Input should be {english}"
            assert translate_pydantic("literal_error", {"expected": english}, text) == (
                f"Debe ser {spanish}"
            )
        schemes = {"expected_schemes": "'http' or 'https'"}
        text = "URL scheme should be 'http' or 'https'"
        assert translate_pydantic("url_scheme", schemes, text) == (
            "Debe empezar por 'http' o 'https'"
        )
        text = "Input should be greater than 1"
        assert translate_pydantic("greater_than", {"gt": 1.0}, text) == "Debe ser mayor que 1"

        # Pydantic writes the limit as the model does, zeros included.
        class _Price(BaseModel):
            price: Decimal = Field(gt=Decimal("1.50"))

        with pytest.raises(ValidationError) as caught:
            await validate(_Price, {"price": "1"})
        assert caught.value.errors["price"] == ["price: Debe ser mayor que 1.50"]


async def test_a_browser_that_changed_language_twice_gets_the_right_messages(
    client: TestClient,
) -> None:
    english = (await client.get("/page")).inertia_page()
    spanish = (await client.get("/page", headers=ES)).inertia_page()
    visit = {"X-Inertia": "true", "X-Inertia-Version": english["version"] or ""}
    both = ",".join((*english["onceProps"], *spanish["onceProps"]))
    page = (
        await client.get("/page", headers={**visit, "X-Inertia-Except-Once-Props": both})
    ).json()
    assert page["props"]["i18n"]["locale"] == "en"
    assert page["onceProps"].keys() == english["onceProps"].keys()
