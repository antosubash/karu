"""The name that mail is sent from when ``mail.from_name`` is not set."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from karu import App, Options
from karu.brand import Brand
from karu.config import read_testing_env


@pytest.mark.parametrize(
    ("app_name", "from_name", "brand", "name"),
    [
        ("Atlas", None, None, "Atlas"),
        ("atlas", None, Brand(name="Atlas Guides"), "Atlas Guides"),
        ("Atlas", "Post", None, "Post"),
        ("Atlas", "", None, ""),
    ],
)
def test_the_default_sender_is_named_after_the_app(
    app_name: str, from_name: str | None, brand: Brand | None, name: str, tmp_path: Path
) -> None:
    app = App(
        Options(
            env=read_testing_env({}, root=tmp_path),
            configure=lambda cfg, _: dataclasses.replace(
                cfg,
                app=dataclasses.replace(cfg.app, name=app_name),
                mail=dataclasses.replace(cfg.mail, from_name=from_name),
            ),
            base_path=tmp_path,
            brand=brand,
        )
    )
    assert app.mail.default_from.name == name
