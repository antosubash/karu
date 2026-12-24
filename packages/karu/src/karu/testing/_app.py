"""Builds the App under test for ``TestClient`` and ``live_server()``."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path

from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.options import Options

__all__ = ["build_test_app"]


def build_test_app(options_or_app: Options | App, env: Mapping[str, str] | None) -> App:
    """Return the App, built with the testing env unless ``Options.env`` is set."""
    if isinstance(options_or_app, App):
        if env is not None:
            raise TypeError("env overrides cannot be passed alongside an existing App.")
        return options_or_app
    opts = options_or_app
    if opts.env is None:
        root = Path(opts.base_path) if opts.base_path is not None else None
        opts = dataclasses.replace(opts, env=read_testing_env(env, root=root))
    elif env:
        merged = {**opts.env.as_dict(), **env}
        opts = dataclasses.replace(opts, env=Env(merged, root=opts.env.root))
    return App(opts)
