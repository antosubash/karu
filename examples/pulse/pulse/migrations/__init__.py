"""Ordered Pulse migrations."""

from __future__ import annotations

from pulse.migrations.m20260101000000_create_ingest import MIGRATION as CREATE_INGEST
from pulse.migrations.m20260101000001_create_rollups import MIGRATION as CREATE_ROLLUPS
from pulse.migrations.m20260101000002_create_alerting import MIGRATION as CREATE_ALERTING

MIGRATIONS = (CREATE_INGEST, CREATE_ROLLUPS, CREATE_ALERTING)

__all__ = ["MIGRATIONS"]
