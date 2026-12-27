"""The name that mail is sent from when ``MAIL_FROM_NAME`` is not set."""

from __future__ import annotations

from pathlib import Path

import pytest

from karu import App, Options
from karu.brand import Brand
from karu.config import read_testing_env


@pytest.mark.parametrize(
    ("env", "brand", "name"),
    [
        ({"APP_NAME": "Atlas"}, None, "Atlas"),
        ({"APP_NAME": "atlas"}, Brand(name="Atlas Guides"), "Atlas Guides"),
        ({"APP_NAME": "Atlas", "MAIL_FROM_NAME": "Post"}, None, "Post"),
        ({"APP_NAME": "Atlas", "MAIL_FROM_NAME": ""}, None, ""),
    ],
)
def test_the_default_sender_is_named_after_the_app(
    env: dict[str, str], brand: Brand | None, name: str, tmp_path: Path
) -> None:
    app = App(Options(env=read_testing_env(env, root=tmp_path), base_path=tmp_path, brand=brand))
    assert app.mail.default_from.name == name
