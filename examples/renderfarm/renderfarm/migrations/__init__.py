"""Ordered migrations for the Render Farm domain tables."""

from renderfarm.migrations.m20260101000000_create_queue_tables import MIGRATION as QUEUE_TABLES
from renderfarm.migrations.m20260101000001_create_scenes import MIGRATION as CREATE_SCENES
from renderfarm.migrations.m20260101000002_create_renders import MIGRATION as CREATE_RENDERS

MIGRATIONS = (QUEUE_TABLES, CREATE_SCENES, CREATE_RENDERS)

__all__ = ["MIGRATIONS"]
