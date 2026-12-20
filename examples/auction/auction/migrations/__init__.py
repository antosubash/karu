"""Ordered migration list."""

from auction.migrations import (
    m20260101000001_create_users,
    m20260101000002_create_auctions,
    m20260101000003_create_queue_tables,
)

MIGRATIONS = (
    m20260101000001_create_users.MIGRATION,
    m20260101000002_create_auctions.MIGRATION,
    m20260101000003_create_queue_tables.MIGRATION,
)
