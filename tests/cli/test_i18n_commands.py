"""``i18n:extract`` and ``i18n:check``, on a small app and on the starter."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from app.bootstrap import STARTER_ROOT, create_options
from karu import App, Options, Registrar
from karu.config import Env, read_testing_env
from karu.crypt import generate_key
from karu.i18n._check import check_app
from karu.i18n._extract import extract_app
from karu.testing import TestClient, assert_translations_complete

HANDLER = """
from karu.i18n import gettext as _, gettext_noop, ngettext

STATUS = gettext_noop("Paid")

def total(n):
    return ngettext("{n} order", "{n} orders", n)

def hello(name):
    return _("Hello {name}", name=name)
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "handlers.py").write_text(HANDLER)
    (tmp_path / "views").mkdir()
    (tmp_path / "views" / "mail.html").write_text('<p>{{ _("Thanks") }}</p>')
    (tmp_path / "Page.tsx").write_text('export const P = () => <b>{_("Save")}</b>;')
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "lib.js").write_text('_("Ignored")')
    return tmp_path


def _env(root: Path, **values: str) -> Env:
    return read_testing_env({"APP_KEY": generate_key(), **values}, root=root)


def _options(root: Path) -> Options:
    return Options(
        env=_env(root),
        base_path=root,
        views_path=str(root / "views"),
        locales_path="locales",
    )


def _app(root: Path) -> App:
    return App(_options(root))


async def _run(root: Path, *argv: str) -> tuple[int, str]:
    async with TestClient(_app(root)) as client:
        result = await client.command().run(*argv)
        return result.exit_code, " ".join(result.output.split())


def _file(root: Path, domain: str = "messages") -> Path:
    return root / "locales" / "es" / "LC_MESSAGES" / f"{domain}.po"


def _translate(path: Path, **strings: str) -> None:
    text = path.read_text(encoding="utf-8")
    for msgid, msgstr in strings.items():
        assert f'msgid "{msgid}"\nmsgstr ""' in text
        text = text.replace(f'msgid "{msgid}"\nmsgstr ""', f'msgid "{msgid}"\nmsgstr "{msgstr}"')
    path.write_text(text, encoding="utf-8")


def _translate_all(root: Path) -> None:
    _translate(_file(root), Paid="Pagado", Thanks="Gracias", **{"Hello {name}": "Hola {name}"})
    path = _file(root)
    text = path.read_text(encoding="utf-8").replace(
        'msgstr[0] ""\nmsgstr[1] ""\nmsgstr[2] ""',
        'msgstr[0] "Un pedido"\nmsgstr[1] "{n} de pedidos"\nmsgstr[2] "{n} pedidos"',
    )
    path.write_text(text, encoding="utf-8")
    _translate(_file(root, "frontend"), Save="Guardar")


async def test_extract_then_translate_then_check(root: Path) -> None:
    code, output = await _run(root, "i18n:extract", "es")
    assert code == 0, output
    messages = _file(root).read_text(encoding="utf-8")
    for text in ("Paid", "Thanks", "{n} order", "Hello {name}"):
        assert f'msgid "{text}"' in messages
    assert "#: app/handlers.py\n" in messages
    assert 'msgid "Save"' in _file(root, "frontend").read_text(encoding="utf-8")
    assert "Ignored" not in _file(root, "frontend").read_text(encoding="utf-8")
    assert not _file(root, "karu").exists()

    code, output = await _run(root, "i18n:check")
    assert code == 1
    assert "not translated: 'Paid'" in output

    _translate_all(root)
    code, output = await _run(root, "i18n:check")
    assert code == 0, output
    assert "Karu's own messages are not translated" in output
    assert_translations_complete(_app(root))


async def test_extract_with_framework_writes_karu_po(root: Path) -> None:
    code, output = await _run(root, "i18n:extract", "--with-framework", "es")
    assert code == 0, output
    karu_po = _file(root, "karu")
    assert karu_po.is_file()
    assert 'msgid "' in karu_po.read_text(encoding="utf-8")

    _translate_all(root)
    code, output = await _run(root, "i18n:check")
    assert code == 0, output
    assert "stay in English" in output  # Karu's own messages are only a note
    assert_translations_complete(_app(root))


async def test_extract_keeps_retires_and_revives_translations(root: Path) -> None:
    await _run(root, "i18n:extract", "es")
    _translate_all(root)
    path = _file(root)
    path.write_text(
        path.read_text(encoding="utf-8").replace('msgid "Paid"', '# Keep it short\nmsgid "Paid"'),
        encoding="utf-8",
    )
    await _run(root, "i18n:extract")
    before = path.read_text(encoding="utf-8")
    assert "# Keep it short" in before
    await _run(root, "i18n:extract")
    assert path.read_text(encoding="utf-8") == before

    handler = root / "app" / "handlers.py"
    handler.write_text(HANDLER.replace('gettext_noop("Paid")', '""'))
    await _run(root, "i18n:extract")
    assert '#~ msgid "Paid"' in path.read_text(encoding="utf-8")
    assert _app(root).translations.catalog("es").gettext("Paid") == "Paid"

    handler.write_text(HANDLER)
    await _run(root, "i18n:extract")
    assert path.read_text(encoding="utf-8") == before


async def test_check_reports_placeholders_and_text_it_cannot_read(root: Path) -> None:
    await _run(root, "i18n:extract", "es")
    _translate_all(root)
    path = _file(root)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("Hola {name}", "Hola {nombre}"), encoding="utf-8")
    (root / "app" / "bad.py").write_text(
        'from karu.i18n import gettext as _\nTITLE = _("Paid")\n\n\n'
        'def f(name):\n    return _(f"Hi {name}")\n'
    )
    code, output = await _run(root, "i18n:check")
    assert code == 1
    for expected in (
        "unknown placeholder {nombre}",
        "missing placeholder {name}",
        "app/bad.py:2",
        "app/bad.py:6",
        "4 problem(s)",
    ):
        assert expected in output, output
    with pytest.raises(AssertionError, match="nombre"):
        assert_translations_complete(_app(root), "es")


async def test_the_commands_explain_what_is_missing(root: Path) -> None:
    code, output = await _run(root, "i18n:extract")
    assert (code, "Name a language" in output) == (1, True)
    code, output = await _run(root, "i18n:extract", "../../etc")
    assert (code, "Invalid locale" in output) == (1, True)
    async with TestClient(Options(env=read_testing_env())) as client:
        result = await client.command().run("i18n:check")
    assert result.exit_code == 1
    assert "locales_path" in result.output


def test_the_starter_is_fully_translated() -> None:
    app = App(create_options(read_testing_env({"APP_KEY": generate_key()}, root=STARTER_ROOT)))
    assert_translations_complete(app)
    assert app.translations.locales == ("en", "es")


def test_the_starter_and_new_apps_share_the_same_hook() -> None:
    template = STARTER_ROOT.parent / "packages/karu/src/karu/_starter_template"
    hook = Path("resources/js/hooks/useI18n.ts")
    assert (template / hook).read_text() == (STARTER_ROOT / hook).read_text()


def _write(path: Path, *pairs: tuple[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    body = "".join(f'msgid "{msgid}"\nmsgstr "{msgstr}"\n\n' for msgid, msgstr in pairs)
    path.write_text(header + body, encoding="utf-8")


async def test_a_regional_language_only_needs_what_differs(root: Path) -> None:
    await _run(root, "i18n:extract", "es")
    _translate_all(root)
    _write(root / "locales/es_MX/LC_MESSAGES/messages.po", ("Paid", "Liquidado"))
    code, output = await _run(root, "i18n:check")
    assert code == 0, output
    assert _app(root).translations.catalog("es-MX").gettext("Paid") == "Liquidado"


async def test_english_needs_no_translation(root: Path) -> None:
    folder = root / "locales" / "en" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    assert (await _run(root, "i18n:check"))[0] == 0
    extract_code, extract_out = await _run(root, "i18n:extract", "en")
    assert extract_code == 0, extract_out
    assert "source language; no translation needed" in extract_out
    assert "to translate" not in extract_out
    code, output = await _run(root, "i18n:check")
    assert code == 0, output


async def test_a_translation_waiting_for_review_never_returns_as_finished(root: Path) -> None:
    await _run(root, "i18n:extract", "es")
    path = _file(root)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace('msgid "Paid"\nmsgstr ""', '#, fuzzy\nmsgid "Paid"\nmsgstr "WRONG"'),
        encoding="utf-8",
    )
    handler = root / "app" / "handlers.py"
    handler.write_text("")
    await _run(root, "i18n:extract")
    handler.write_text(HANDLER)
    await _run(root, "i18n:extract")
    assert _app(root).translations.catalog("es").gettext("Paid") == "Paid"


async def test_extract_keeps_overrides_of_package_translations(root: Path, tmp_path: Path) -> None:
    package = tmp_path / "storage" / "package"
    _write(package / "es/LC_MESSAGES/messages.po", ("Invoice", "Factura"))

    class Billing:
        name = "billing"

        def register(self, r: Registrar) -> None:
            r.translations(package)

    _write(_file(root), ("Invoice", "Recibo"), ("Gone", "Ido"))
    options = dataclasses.replace(_app(root).options, packages=[Billing()])
    async with TestClient(options) as client:
        assert (await client.command().run("i18n:extract")).exit_code == 0
    app = App(options)
    assert app.translations.catalog("es").gettext("Invoice") == "Recibo"
    assert '#~ msgid "Gone"' in _file(root).read_text(encoding="utf-8")


async def test_extract_lists_package_texts_for_a_language_the_package_lacks(
    root: Path, tmp_path: Path
) -> None:
    package = tmp_path / "storage" / "package"
    _write(package / "es/LC_MESSAGES/messages.po", ("Invoice", "Factura"))
    _write(package / "zh_hant/LC_MESSAGES/messages.po", ("Invoice", "發票"))

    class Billing:
        name = "billing"

        def register(self, r: Registrar) -> None:
            r.translations(package)

    options = dataclasses.replace(_app(root).options, packages=[Billing()])
    async with TestClient(options) as client:
        run = client.command().run("i18n:extract", "ar", "es", "zh_Hant_TW")
        assert (await run).exit_code == 0
    arabic = root / "locales/ar/LC_MESSAGES/messages.po"
    # By default, i18n:extract skips untranslated package strings so apps aren't flooded.
    assert 'msgid "Invoice"' not in arabic.read_text(encoding="utf-8")

    # Translating app strings passes i18n:check with an informational note about the package gap.
    _translate(arabic, Paid="مدفوع", Thanks="شكراً", **{"Hello {name}": "مرحبا {name}"})
    arabic.write_text(
        arabic.read_text(encoding="utf-8").replace(
            'msgstr[0] ""\nmsgstr[1] ""\nmsgstr[2] ""\nmsgstr[3] ""\nmsgstr[4] ""\nmsgstr[5] ""',
            'msgstr[0] "0"\nmsgstr[1] "1"\nmsgstr[2] "2"\nmsgstr[3] "{n}"\n'
            'msgstr[4] "{n}"\nmsgstr[5] "{n}"',
        ),
        encoding="utf-8",
    )
    _translate(root / "locales/ar/LC_MESSAGES/frontend.po", Save="حفظ")
    async with TestClient(options) as client:
        check = await client.command().run("i18n:check", "ar")
        assert check.exit_code == 0, check.output
        assert "1 package message stays in English" in check.output
    assert_translations_complete(App(options), "ar")

    # Passing --with-packages opts in and adds the package gap to languages the package lacks.
    async with TestClient(options) as client:
        run = client.command().run("i18n:extract", "--with-packages", "ar", "es", "zh_Hant_TW")
        assert (await run).exit_code == 0
    assert 'msgid "Invoice"' in arabic.read_text(encoding="utf-8")
    # The package speaks these itself, or a parent of them, so the app has nothing to add.
    for spoken in (_file(root), root / "locales/zh_Hant_TW/LC_MESSAGES/messages.po"):
        assert 'msgid "Invoice"' not in spoken.read_text(encoding="utf-8")

    # Once opted in via messages.po, i18n:check fails until the package string is translated.
    async with TestClient(options) as client:
        check_missing = await client.command().run("i18n:check", "ar")
        assert check_missing.exit_code == 1
        assert "not translated: 'Invoice'" in check_missing.output
    _translate(arabic, Invoice="فاتورة")
    async with TestClient(options) as client:
        check_done = await client.command().run("i18n:check", "ar")
        assert check_done.exit_code == 0, check_done.output
        assert "package message" not in check_done.output


async def test_scan_skips_hidden_files_and_only_top_level_output(root: Path) -> None:
    (root / "app" / ".#handlers.py").symlink_to(root / "nowhere")
    for folder in ("public", "app/public"):
        (root / folder).mkdir()
        (root / folder / "page.py").write_text(f'def f():\n    return _("In {folder}")\n')
    code, output = await _run(root, "i18n:extract", "es")
    assert code == 0, output
    assert ".#handlers.py" not in output  # An editor's lock file.
    messages = _file(root).read_text(encoding="utf-8")
    assert "In app/public" in messages
    assert '"In public"' not in messages


async def test_extract_only_warns_about_text_it_would_miss(root: Path) -> None:
    (root / "app" / "calls.py").write_text(
        "from karu.i18n import gettext as _\n\n\n"
        "def fine(row, labels):\n"
        '    return _(row["status"]), _(labels.get("title")), _(row["a"] + row["b"])\n\n\n'
        "def missed(name, new):\n"
        '    _("Hi " + name)\n'
        '    _("Hi {}".format(name))\n'
        '    _("New" if new else "Old")\n'
        '    _("")\n'
    )
    (root / "views" / "calls.html").write_text(
        '{{ _(row["status"]) }}{{ _(labels.get("title")) }}\n'
        '{{ _("Hi " ~ name) }}\n{{ _("Hi %s"|format(name)) }}\n{{ _("New" if new else "Old") }}\n'
    )
    found = extract_app(root, _app(root).views)
    assert (None, "") not in found.messages["messages"]
    problems = found.problems
    assert [p.partition(": ")[0] for p in problems] == [
        *(f"app/calls.py:{line}" for line in (9, 10, 11)),
        *(f"views/calls.html:{line}" for line in (2, 3, 4)),
    ]


async def test_check_knows_folder_names_and_the_default_language(root: Path) -> None:
    await _run(root, "i18n:extract", "es_MX")
    report = check_app(_app(root), ["es_MX"])
    assert any("not translated: 'Paid'" in p for p in report.problems)
    german = dataclasses.replace(
        _options(root),
        configure=lambda cfg, _: dataclasses.replace(
            cfg, app=dataclasses.replace(cfg.app, locale="de")
        ),
    )
    assert any("APP_LOCALE is 'de'" in p for p in check_app(App(german)).problems)


async def test_extract_refuses_a_plural_rule_browsers_cannot_use(root: Path) -> None:
    (root / "Page.tsx").write_text('ngettext("{n} order", "{n} orders", n)')
    code, output = await _run(root, "i18n:extract", "kw")
    assert (code, "not supported in the browser" in output) == (1, True)
    assert _app(root).translations.locales == ("en",)


async def test_a_language_babel_does_not_know_uses_the_plurals_of_its_parent(root: Path) -> None:
    for _ in range(2):  # The second run reads what the first one wrote.
        code, output = await _run(root, "i18n:extract", "es-FR")
        assert code == 0, output
    path = root / "locales" / "es_FR" / "LC_MESSAGES" / "messages.po"
    assert "Plural-Forms: nplurals=3" in path.read_text(encoding="utf-8")
    path.write_text(path.read_text(encoding="utf-8").replace("Language: es", "Language: es_FR"))
    await _run(root, "i18n:extract")
    assert "Plural-Forms: nplurals=3" in path.read_text(encoding="utf-8")
    code, output = await _run(root, "i18n:extract", "tlh")
    assert (code, "no plural rule" in output) == (1, True)


def test_check_reads_the_apps_folder_from_anywhere(
    root: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "locales" / "es" / "LC_MESSAGES").mkdir(parents=True)
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
    env = read_testing_env({"APP_KEY": generate_key()})
    app = App(dataclasses.replace(_options(root), env=env))
    with pytest.raises(AssertionError, match="missing; run i18n:extract es"):
        assert_translations_complete(app)


async def test_extract_writes_nothing_while_a_file_cannot_be_read(root: Path) -> None:
    await _run(root, "i18n:extract", "es")
    before = _file(root).read_text(encoding="utf-8")
    (root / "views" / "._mail.html").write_bytes(b"\xff")  # Hidden files don't count.
    assert (await _run(root, "i18n:extract"))[0] == 0
    (root / "views" / "mail.html").write_text("{% if %}")
    code, output = await _run(root, "i18n:extract")
    assert (code, "mail.html" in output) == (1, True)
    assert _file(root).read_text(encoding="utf-8") == before
