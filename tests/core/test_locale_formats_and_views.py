"""Dates and numbers per language, and warnings for missing template variables."""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from karu import App, Options
from karu.config.env import read_testing_env
from karu.errors import KaruError
from karu.i18n import format_currency, format_date, format_datetime, format_time, set_locale
from karu.view import ViewEngine

_MOMENT = dt.datetime(2026, 3, 1, 23, 30)


def _app(tmp_path: Path, timezone: str = "UTC", **env: str) -> App:
    (tmp_path / "locales" / "de" / "LC_MESSAGES").mkdir(parents=True)
    return App(
        Options(
            env=read_testing_env(env),
            locales_path=str(tmp_path / "locales"),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, app=dataclasses.replace(cfg.app, timezone=timezone)
            ),
        )
    )


async def test_formats_follow_the_language_and_the_app_timezone(tmp_path: Path) -> None:
    app = _app(tmp_path, timezone="Europe/Berlin")
    async with app.scope():
        assert format_date(_MOMENT) == "Mar 2, 2026"
        assert format_date(_MOMENT.date()) == "Mar 1, 2026"
        set_locale("de")
        assert format_date(_MOMENT, "long") == "2. März 2026"
        assert "00:30" in format_datetime(_MOMENT)
        assert format_currency(Decimal("1234.5"), "eur") == "1.234,50\xa0€"
        with pytest.raises(TypeError, match="missing value"):
            format_date(None)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("moment", "zone", "day"),
    [
        (dt.datetime(9999, 12, 31, 23, 59, 59, tzinfo=dt.UTC), "Europe/Berlin", "Dec 31, 9999"),
        (dt.datetime(1, 1, 1, tzinfo=dt.UTC), "America/New_York", "Jan 1, 1"),
    ],
)
async def test_a_moment_at_the_end_of_the_calendar_is_shown(
    tmp_path: Path, moment: dt.datetime, zone: str, day: str
) -> None:
    app = _app(tmp_path, timezone=zone)
    template = app.views.env.from_string("{{ at|strftime('%d.%m. %H:%M') }}")
    async with app.scope():
        assert format_date(moment) == day
        assert format_datetime(moment).startswith(day)
        assert "UTC" in format_time(moment, "long")
        assert template.render(at=moment) == f"{moment:%d.%m. %H:%M}"


async def test_strftime_shows_the_apps_time_without_babel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "babel", None)
    app = _app(tmp_path, timezone="Europe/Berlin")
    template = app.views.env.from_string(
        "{{ at|strftime('%d.%m.%Y %H:%M') }}{{ typo|strftime('') }}"
    )
    async with app.scope():
        assert template.render(at=_MOMENT) == "02.03.2026 00:30"
        assert template.render(at=_MOMENT.date()) == "01.03.2026 00:00"
        assert "09:15" in template.render(at=dt.time(9, 15))
        with pytest.raises(TypeError, match="missing value"):
            template.render(at=None)
        with pytest.raises(KaruError, match="strftime"):
            format_date(_MOMENT)


async def test_an_unsupported_language_says_how_to_add_it(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.scope():
        with pytest.raises(ValueError, match="i18n:extract fr"):
            set_locale("fr")
        with pytest.raises(ValueError, match=r"\)\.$"):
            set_locale("$(rm -rf)")


def _render(tmp_path: Path, template: str, **env: object) -> str:
    (tmp_path / "page.html").write_text(template, encoding="utf-8")
    return ViewEngine(tmp_path, **env).render("page")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("template", ["{{ typo }}", "{% for x in typo %}{% endfor %}"])
def test_missing_variables_are_warned_about_in_development(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, template: str
) -> None:
    with caplog.at_level(logging.WARNING, "karu.view"):
        assert _render(tmp_path, template, app_env="local") == ""
    assert "'typo' is undefined" in caplog.text


def test_testing_for_a_variable_and_production_stay_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    checks = "{% if typo %}x{% endif %}{{ typo is defined }}{{ typo|default('d') }}"
    with caplog.at_level(logging.WARNING, "karu.view"):
        assert _render(tmp_path, checks, app_env="local") == "Falsed"
        assert _render(tmp_path, "{{ typo }}{{ typo|dateformat }}", app_env="production") == ""
    assert not caplog.records


async def test_filters_on_literals_follow_each_language_and_plain_times_have_no_zone(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    (tmp_path / "page.html").write_text("{{ 1234.5|decimalformat }}", encoding="utf-8")
    engine = ViewEngine(tmp_path)
    async with app.scope():
        assert engine.render("page") == "1,234.5"
        set_locale("de")
        assert engine.render("page") == "1.234,5"
        assert format_time(dt.time(9, 0), "short") == "09:00"
        with pytest.raises(ValueError, match="no time zone"):
            format_time(dt.time(9, 0), "full")
        with pytest.raises(ValueError, match="no time zone"):
            format_time(dt.time(9, 0), "HH:mm zzzz")
