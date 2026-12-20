"""Request schemas (Pydantic) plus the async DB rules that go with them."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from auction.models import OPEN, Auction, User
from karu.hash import PasswordRule
from karu.validation import Exists, Password, Sometimes, Unique, field

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class RegisterForm(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(pattern=EMAIL_PATTERN, max_length=255)
    password: str = Field(min_length=8, max_length=200)


def register_rules() -> tuple[Any, ...]:
    return (
        field("email", Unique(User, "email", message="That email is already registered.")),
        field("password", Password(PasswordRule().min(8))),
    )


class LoginForm(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN)
    password: str = Field(min_length=1)


class CreateAuctionForm(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    starting_price: int = Field(gt=0, le=10_000_000_00, description="cents")
    min_increment: int = Field(default=100, gt=0, le=1_000_000_00)
    duration_minutes: int = Field(default=60, ge=1, le=60 * 24 * 7)


class UpdateAuctionForm(BaseModel):
    """PATCH semantics: omitted keys stay ``UNSET``; explicit ``null`` clears the description."""

    title: Sometimes[str] = Sometimes()
    description: Sometimes[str | None] = Sometimes()
    min_increment: Sometimes[int] = Sometimes()


class BidForm(BaseModel):
    amount: int = Field(gt=0, le=10_000_000_00, description="cents")


class WatchForm(BaseModel):
    auction_id: int = Field(gt=0)


def watch_rules() -> tuple[Any, ...]:
    return (field("auction_id", Exists(Auction, "id", where={"status": OPEN})),)
