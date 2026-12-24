"""Reading, writing and looking up ``.po`` files."""

from __future__ import annotations

import gettext as stdlib_gettext
import os
import sys
from pathlib import Path

import pytest
from po_files import HEADER, pair, write_po
from pydantic_core._pydantic_core import list_all_errors

from karu import App, Options
from karu._internal.errors import StartupError
from karu.config import read_testing_env
from karu.i18n import TranslationFileError, Translations, normalize_locale
from karu.i18n._extract import scan_script
from karu.i18n._framework import framework_messages
from karu.i18n._plurals import plural_table
from karu.i18n._po import new_po
from karu.i18n._pydantic import _NOT_FOR_USERS, pydantic_messages


def test_only_finished_translations_are_used(tmp_path: Path) -> None:
    body = (
        pair("Yes", "Sí")
        + "#, fuzzy\n"
        + pair("Maybe", "Quizá")
        + pair("No", "")
        + 'msgid "{n} day"\nmsgid_plural "{n} days"\nmsgstr[0] "{n} día"\nmsgstr[1] ""\n\n'
        + '#~ msgid "Old"\n#~ msgstr "Viejo"\n'
    )
    write_po(tmp_path, "es", body)
    write_po(tmp_path, "es", body, "frontend")
    translations = Translations(tmp_path)
    catalog = translations.catalog("es")
    assert isinstance(catalog, stdlib_gettext.GNUTranslations)
    texts = ("Yes", "Maybe", "No", "Old")
    assert [catalog.gettext(t) for t in texts] == ["Sí", "Maybe", "No", "Old"]
    assert catalog.ngettext("{n} day", "{n} days", 1) == "{n} day"
    assert translations.frontend("es")[1]["catalogs"][0]["messages"] == {"Yes": "Sí"}


def test_a_regional_file_with_gaps_does_not_hide_its_parent(tmp_path: Path) -> None:
    days = 'msgid "{n} day"\nmsgid_plural "{n} days"\nmsgstr[0] "%s"\nmsgstr[1] "%s"\n'
    write_po(tmp_path, "es", days % ("{n} día", "{n} días"))
    write_po(tmp_path, "es_MX", days % ("", ""))
    assert Translations(tmp_path).catalog("es-MX").ngettext("{n} day", "{n} days", 2) == "{n} días"


def test_babel_is_only_needed_for_translation_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("babel", "babel.messages", "babel.messages.catalog", "babel.messages.pofile"):
        monkeypatch.setitem(sys.modules, name, None)
    assert Translations(tmp_path).locales == ("en",)
    write_po(tmp_path, "es", pair("Yes", "Sí"))
    with pytest.raises(TranslationFileError, match=r"karu\[i18n\]"):
        Translations(tmp_path)


@pytest.mark.parametrize(
    "body",
    [
        'msgid "no translation line"\n',
        "<<<<<<< HEAD\n" + pair("Hi", "Hola"),
        'msgid "a"\nmsgid_plural "b"\nmsgstr[2] "too many"\n',
        "nonsense\n",
    ],
)
def test_a_broken_file_names_the_file_and_line(tmp_path: Path, body: str) -> None:
    path = write_po(tmp_path, "es", body)
    with pytest.raises(TranslationFileError) as caught:
        Translations(tmp_path)
    assert str(path) in str(caught.value)


@pytest.mark.parametrize(
    "rule",
    [
        "nplurals=2; plural=__import__('os');",
        "nplurals=1; plural=n;",
        "nplurals=2; plural=1 % n;",
    ],
)
def test_unsafe_or_wrong_plural_rules_are_refused(tmp_path: Path, rule: str) -> None:
    path = write_po(tmp_path, "es", "")
    path.write_text(HEADER.replace("nplurals=2; plural=(n != 1);", rule), encoding="utf-8")
    with pytest.raises(TranslationFileError, match=r"messages\.po"):
        Translations(tmp_path)


@pytest.mark.parametrize("locale", ["en", "es", "fr", "ru", "pl", "ar", "ja", "ta", "pt-BR"])
def test_browser_plural_table_agrees_with_gettext(locale: str) -> None:
    po = new_po(locale)
    count, expression = po.num_plurals, po.plural_expr
    rule = stdlib_gettext.c2py(expression)
    table = plural_table(expression)
    assert len(table) == 201
    assert max(table) < count
    for n in (0, 1, 2, 5, 11, 21, 111, 199, 200, 201, 1011, 1_000_000, 1_000_001):
        large = 200 if n % 1_000_000 == 0 else 100 + n % 100
        assert table[n if n < 200 else large] == rule(n), n


def test_locale_names_are_normalized() -> None:
    names = ["pt_br", "PT-BR", "es", "zh_hant_tw", "es-419", "en_US.UTF-8"]
    tags = ["pt-BR", "pt-BR", "es", "zh-Hant-TW", "es-419", "en-US"]
    assert [normalize_locale(n) for n in names] == tags
    for bad in ("", "../etc", "e", "es/..", "sr@latin"):
        with pytest.raises(ValueError, match="Invalid locale"):
            normalize_locale(bad)


def test_lookup_falls_back_from_region_to_language_to_packages(tmp_path: Path) -> None:
    app, package = tmp_path / "app", tmp_path / "package"
    write_po(app, "es", pair("Car", "Coche") + pair("Hello", "Hola"))
    write_po(app, "es_MX", pair("Car", "Carro"))
    write_po(package, "es", pair("Hello", "Paquete") + pair("Invoice", "Factura"))
    write_po(package, "de", pair("Invoice", "Rechnung"))
    tr = Translations(app, package_paths=(package,))
    assert tr.locales == ("en", "es", "es-MX")  # a package alone does not add a language
    mexico, spain = tr.catalog("es-MX"), tr.catalog("es")
    assert [mexico.gettext(t) for t in ("Car", "Hello", "Invoice")] == ["Carro", "Hola", "Factura"]
    assert spain.gettext("Car") == "Coche"
    assert tr.catalog("de").gettext("Invoice") == "Invoice"


def test_language_negotiation(tmp_path: Path) -> None:
    for name in ("es", "pt_BR", "fr"):
        write_po(tmp_path, name, "")
    tr = Translations(tmp_path)
    cases = {
        "es-MX,es;q=0.9": "es",
        "de, fr;q=0.4, es;q=0.8": "es",
        "pt": "pt-BR",
        "pt-PT": "pt-BR",
        "es;q=0, fr;q=0.1": "fr",
        "*": "en",
        "de, *;q=0.1": "en",
        "": None,
        "\x00;;;q=x,,": None,
    }
    assert {header: tr.negotiate(header) for header in cases} == cases


def test_frontend_payload_changes_its_key_with_its_content(tmp_path: Path) -> None:
    path = write_po(tmp_path, "es", pair("Hi", "Hola"), "frontend")
    key, payload = Translations(tmp_path).frontend("es")
    assert payload["catalogs"][0]["messages"] == {"Hi": "Hola"}
    assert key.startswith("i18n:es:")
    path.write_text(HEADER + pair("Hi", "Buenas"), encoding="utf-8")
    assert Translations(tmp_path).frontend("es")[0] != key


def test_edited_files_reload_only_when_asked_and_survive_a_mistake(tmp_path: Path) -> None:
    path = write_po(tmp_path, "es", pair("Hi", "Hola"))
    live, fixed = Translations(tmp_path, auto_reload=True), Translations(tmp_path)

    def edit(text: str, stamp: int) -> None:
        path.write_text(text, encoding="utf-8")
        os.utime(path, ns=(stamp, stamp))
        live.refresh()
        fixed.refresh()

    edit(HEADER + pair("Hi", "Buenas"), 10**18)
    assert live.catalog("es").gettext("Hi") == "Buenas"
    assert fixed.catalog("es").gettext("Hi") == "Hola"
    edit(HEADER + "broken", 2 * 10**18)
    assert live.catalog("es").gettext("Hi") == "Buenas"


def test_a_missing_plural_header_is_reported_with_the_line_to_add(tmp_path: Path) -> None:
    path = write_po(tmp_path, "es", "")
    days = 'msgid "{n} day"\nmsgid_plural "{n} days"\nmsgstr[0] "día"\nmsgstr[1] "días"\n'
    path.write_text(pair("Yes", "Sí"), encoding="utf-8")
    assert Translations(tmp_path).catalog("es").gettext("Yes") == "Sí"
    path.write_text(days, encoding="utf-8")
    with pytest.raises(TranslationFileError, match=r'add "Plural-Forms: nplurals=3'):
        Translations(tmp_path)


def test_a_file_that_cannot_be_opened_is_reported(tmp_path: Path) -> None:
    write_po(tmp_path, "es", pair("Yes", "Sí")).with_name("karu.po").symlink_to("nowhere")
    with pytest.raises(TranslationFileError, match=r"karu\.po"):
        Translations(tmp_path)


def test_every_problem_is_reported_when_the_app_starts(tmp_path: Path) -> None:
    write_po(tmp_path, "es", "broken")
    write_po(tmp_path, "fr", pair("Hi", "Salut"), "mesages")
    with pytest.raises(StartupError) as caught:
        App(Options(env=read_testing_env(), locales_path=str(tmp_path)))
    text = str(caught.value)
    assert "messages.po" in text
    assert "mesages.po" in text


def test_script_scanner_reads_quotes_escapes_and_line_breaks() -> None:
    source = r"""
    _("Don't"); _('It\'s \u00e9'); _(
      `Plain`,
    ); ngettext("{n} a", "{n} b", count); pgettext("menu", "Open", { x });
    _(variable); _(`Hi ${name}`); my_("no"); i18n._("Save"); ngettext("one", other, 2);
    """
    calls = [(name, strings) for _, name, strings in scan_script(source)]
    assert calls == [
        ("_", ("Don't",)),
        ("_", ("It's é",)),
        ("_", ("Plain",)),
        ("ngettext", ("{n} a", "{n} b")),
        ("pgettext", ("menu", "Open")),
        ("_", None),
        ("_", ("Save",)),
        ("ngettext", None),
    ]


def test_script_scanner_finds_text_behind_comments_and_choices() -> None:
    source = r"""
    _(/* a button */ "Save"); ngettext( // Translators: a badge
      "{n} new", /* more */ "{n} news" /* end */, n); _(busy ? "Saving" : "Save");
    _((x) ? ("A") : b); _(title || "Untitled"); _("Hi " + name); _(ok && "Yes");
    _(labels["title"]); _(t.get("title")); _(status === "x" ? a : b); _(find({ a: "b" }));
    """
    assert [strings for _, _, strings in scan_script(source)] == [
        ("Save",),
        ("{n} new", "{n} news"),
        *[None] * 5,
    ]


def test_script_scanner_survives_many_comments() -> None:
    source = '_("abc" ' + "/* a */ " * 200 + "x)"
    assert [strings for _, _, strings in scan_script(source)] == [None]


def test_script_scanner_joins_escaped_emoji() -> None:
    ((_, _, strings),) = scan_script(r'_("\uD83D\uDE00 hi")')
    assert strings == ("\N{GRINNING FACE} hi",)


def test_the_apps_general_file_beats_a_packages_regional_one(tmp_path: Path) -> None:
    write_po(tmp_path / "app", "es", pair("Hi", "App"))
    write_po(tmp_path / "app", "es_MX", "")
    write_po(tmp_path / "package", "es_MX", pair("Hi", "Paquete"))
    translations = Translations(tmp_path / "app", package_paths=[tmp_path / "package"])
    assert translations.catalog("es-MX").gettext("Hi") == "App"


def test_chinese_readers_get_their_script(tmp_path: Path) -> None:
    def match(wanted: str, *locales: str) -> str | None:
        root = tmp_path / "-".join(locales)
        for locale in locales:
            write_po(root, locale, "")
        return Translations(root).match(wanted)

    both = ("zh_Hans", "zh_Hant")
    assert [match(x, *both) for x in ("zh-TW", "zh-HK", "zh-Hant-TW")] == ["zh-Hant"] * 3
    assert [match(x, *both) for x in ("zh-CN", "zh", "zh-Hans-HK")] == ["zh-Hans"] * 3
    assert match("zh-TW", "zh", "zh_Hant") == "zh-Hant"
    assert match("zh-Hant", "zh_CN", "zh_TW") == "zh-TW"
    assert [match("zh-TW", "zh"), match("zh", "zh_Hant")] == ["zh", "zh-Hant"]
    assert match("zh-TW", "zh_Hans") is None


def test_another_region_is_better_than_another_language(tmp_path: Path) -> None:
    write_po(tmp_path, "es", "")
    write_po(tmp_path, "pt_BR", "")
    translations = Translations(tmp_path, default="en-US")
    assert translations.negotiate("en-GB,es;q=0.5") == "en-US"
    assert translations.negotiate("pt-PT,es;q=0.4") == "pt-BR"


def test_framework_messages_cover_rules_errors_and_pydantic() -> None:
    found = {m.msgid: m.plural for m in framework_messages()}
    for text in (
        "The {field} has already been taken.",
        "Not Found",
        "Field required",
        "{model} not found.",
        "CSRF token mismatch: no active session.",
        "OAuth authentication failed.",
        "OAuth pending login state has expired.",
        "Input should be a valid dictionary or instance of {class_name}",
        "Input should be null",
    ):
        assert text in found, text
    assert found["The password must be at least {n} character."] is not None
    assert not [text for text in found if "{expected_plural}" in text]


def test_no_message_of_a_new_pydantic_version_is_left_out() -> None:
    texts = {singular for singular, _ in pydantic_messages()}
    for error in list_all_errors():
        if _NOT_FOR_USERS.match(error["type"]):
            continue
        for template in (error["message_template_python"], error.get("message_template_json")):
            assert template is None or template.replace("{expected_plural}", "") in texts, error
