"""Ordered migration registry."""

from __future__ import annotations

from kanban.migrations import (
    m20260201000001_create_users as m1,
)
from kanban.migrations import (
    m20260201000002_create_boards as m2,
)
from kanban.migrations import (
    m20260201000003_create_columns_cards as m3,
)
from kanban.migrations import (
    m20260201000004_create_comments_activities as m4,
)
from kanban.migrations import (
    m20260201000005_create_sessions as m5,
)

MIGRATIONS = (m1.MIGRATION, m2.MIGRATION, m3.MIGRATION, m4.MIGRATION, m5.MIGRATION)
