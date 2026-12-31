"""Building blocks for models written with SQLAlchemy's ORM."""

from karu._internal.scope import all_tenants
from karu.orm._output import HIDDEN, hidden_fields
from karu.orm.audit import Auditable
from karu.orm.events import (
    Created,
    Creating,
    Deleted,
    Deleting,
    Restored,
    Restoring,
    Saved,
    Saving,
    Updated,
    Updating,
    is_muted,
    muted,
)
from karu.orm.model import Model, SoftDeletes, Timestamps, UlidKey, Uuid7Key
from karu.orm.pagination import cursor_paginate, from_key, from_route, paginate, simple_paginate
from karu.orm.session import force_delete
from karu.orm.tenants import TenantError, TenantOwned
from karu.orm.types import EncryptedText, Json, Numeric, TimeOfDay, UtcDateTime, Uuid

__all__ = [
    "HIDDEN",
    "Auditable",
    "Created",
    "Creating",
    "Deleted",
    "Deleting",
    "EncryptedText",
    "Json",
    "Model",
    "Numeric",
    "Restored",
    "Restoring",
    "Saved",
    "Saving",
    "SoftDeletes",
    "TenantError",
    "TenantOwned",
    "TimeOfDay",
    "Timestamps",
    "UlidKey",
    "Updated",
    "Updating",
    "UtcDateTime",
    "Uuid",
    "Uuid7Key",
    "all_tenants",
    "cursor_paginate",
    "force_delete",
    "from_key",
    "from_route",
    "hidden_fields",
    "is_muted",
    "muted",
    "paginate",
    "simple_paginate",
]
