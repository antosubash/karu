"""The layout that Karu's own mails and those of packages share."""

from __future__ import annotations

import pytest
from markupsafe import Markup

from karu.brand import Brand, ThemeTokens
from karu.brand.contrast import contrast_ratio
from karu.i18n import use_locale
from karu.mail import branded_html, notice_html


def test_the_content_is_escaped_unless_it_is_markup() -> None:
    brand = Brand(name="Acme & Co")

    html = branded_html("A <b> title", "<script>", brand=brand)
    assert "&lt;script&gt;" in html
    assert "A &lt;b&gt; title" in html
    assert "Acme &amp; Co" in html
    assert "<em>kept</em>" in branded_html("t", Markup("<em>kept</em>"), brand=brand)


def test_the_mail_is_in_the_current_language_and_direction() -> None:
    with use_locale("en"):
        assert '<html lang="en" dir="ltr">' in branded_html("t", "c", brand=Brand())


def test_notice_mail_uses_the_given_brand_and_escapes_its_texts() -> None:
    brand = Brand(name="Meridian", tokens=ThemeTokens(accent="#8a1c4a", on_accent="#ffffff"))
    html = notice_html(
        "<Hi>", "a", "b", button="Confirm", url="https://example.org/?a=1&b=2", brand=brand
    )
    assert "Meridian" in html
    assert 'bgcolor="#8a1c4a"' in html
    assert "&lt;Hi&gt;" in html
    assert 'href="https://example.org/?a=1&amp;b=2"' in html


@pytest.mark.parametrize(
    ("accent", "shade"),
    [("#0b6072", "#084c5b"), ("#fc0", "#594700"), ("#ffffff", "#3f3f3f"), ("#000000", "#000000")],
)
def test_the_name_is_readable_on_a_deep_shade_of_the_accent(accent: str, shade: str) -> None:
    brand = Brand(name="<Meridian>", tokens=ThemeTokens(accent=accent, on_accent="#111111"))
    html = branded_html("t", "c", brand=brand)

    assert f'<tr><td bgcolor="{shade}"' in html
    assert contrast_ratio(shade, "#ffffff") >= 7
    assert "&lt;Meridian&gt;" in html


def test_a_mail_without_a_brand_name_has_no_band() -> None:
    assert "border-radius:16px 16px" not in branded_html("t", "c", brand=Brand(name=""))
