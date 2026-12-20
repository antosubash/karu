"""Pydantic request schemas (validated through ``karu.validation``)."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from karu.validation import Sometimes


def _strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


class RegisterForm(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=200)
    password_confirmation: str = ""

    @field_validator("name", "email", mode="before")
    @classmethod
    def _trim(cls, value: object) -> object:
        return _strip(value)


class LoginForm(BaseModel):
    email: str = Field(min_length=1)
    password: str = Field(min_length=1)
    remember: bool = False


class BoardForm(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: Sometimes[str | None] = Sometimes()


class ColumnForm(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class CardForm(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    column_id: int
    description: Sometimes[str | None] = Sometimes()
    assignee_id: Sometimes[int | None] = Sometimes()


class CardPatch(BaseModel):
    version: int = Field(ge=1)
    title: Sometimes[str] = Sometimes()
    description: Sometimes[str | None] = Sometimes()
    assignee_id: Sometimes[int | None] = Sometimes()


class MoveForm(BaseModel):
    column_id: int
    position: int = Field(ge=0)
    version: int = Field(ge=1)


class CommentForm(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class InviteForm(BaseModel):
    email: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
