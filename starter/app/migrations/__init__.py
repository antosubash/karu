"""Migration definitions for the Karu starter application."""

from __future__ import annotations

from app.migrations.m20260101000000_create_notes import MIGRATION as CREATE_NOTES

MIGRATIONS = (CREATE_NOTES,)

__all__ = ["MIGRATIONS"]
