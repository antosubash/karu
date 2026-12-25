"""The signed-in user."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models import User
from karu.auth import require_user
from karu.web import Request, Response, json_response


class UserItem(BaseModel):
    """What a client gets to see of a user."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    email_verified_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None


async def show(request: Request) -> Response:
    """Return the currently authenticated user."""
    del request
    return json_response(UserItem.model_validate(require_user(User)))
