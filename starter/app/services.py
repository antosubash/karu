"""Shared services for the Karu starter application, built once at startup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from karu import services_of
from karu.config import Env


@dataclass(slots=True)
class Services:
    """Your application's own clients. Every request, job and command shares them."""

    @classmethod
    def build(cls, env: Env) -> Self:
        """Construct each service from typed settings, e.g. ``env.secret("STRIPE_KEY")``."""
        del env
        return cls()


def services() -> Services:
    """The services of the current application."""
    return services_of(Services)
