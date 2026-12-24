"""Turn a feature on for a share of scopes, without storing anything per scope."""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from typing import Any

from karu.feature.scope import serialize_scope

__all__ = ["Rollout"]

_logger = logging.getLogger("karu.feature")
_BUCKETS = 10_000


@dataclasses.dataclass(frozen=True, slots=True)
class Rollout:
    """A feature definition that is on for ``percent`` of scopes.

    Each scope lands in a fixed place for each flag, so it keeps its answer between requests,
    and raising the percentage only ever adds scopes. Nothing is written to the feature store;
    ``activate()`` and ``deactivate()`` still decide for one scope.
    """

    percent: float
    salt: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.percent, bool) or not 0 <= self.percent <= 100:
            raise ValueError(f"Rollout percent must be from 0 to 100, got {self.percent!r}.")

    def __call__(self, scope: Any) -> bool:
        if self.percent in (0, 100):
            return self.percent == 100
        if scope is None:
            _logger.warning(
                "feature.rollout_without_scope: %r is off for a check without a scope; pass a "
                "user or karu.feature.visitor(request)",
                self.salt,
            )
            return False
        digest = hashlib.sha256(f"{self.salt}\0{serialize_scope(scope)}".encode()).digest()
        return int.from_bytes(digest[:8]) % _BUCKETS < self.percent * (_BUCKETS / 100)
