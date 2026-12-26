"""The layout that Karu's own mails and those of packages share."""

from __future__ import annotations

from markupsafe import Markup

from karu.brand import Brand
from karu.i18n import use_locale
from karu.mail import branded_html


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
