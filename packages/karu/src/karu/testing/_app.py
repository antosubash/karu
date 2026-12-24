"""The App that ``TestClient`` and ``live_server()`` run."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.options import Options

__all__ = ["app_under_test"]


def app_under_test(options_or_app: Options | App, env: Mapping[str, str] | None) -> App:
    """Return the given App, or build one from Options with the testing env and ``env``."""
    if isinstance(options_or_app, App):
        if env is not None:
            raise TypeError("env overrides cannot be passed alongside an existing App.")
        return options_or_app
    opts = options_or_app
    if opts.env is None:
        opts = dataclasses.replace(opts, env=read_testing_env(env))
    elif env:
        merged = {**opts.env.as_dict(), **env}
        opts = dataclasses.replace(opts, env=Env(merged, root=opts.env.root))
    return App(opts)
