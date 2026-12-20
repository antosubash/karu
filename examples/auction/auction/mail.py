"""Mailables sent (via the queue) when users are outbid or an auction closes."""

from __future__ import annotations

from dataclasses import dataclass

from karu import number
from karu.mail import Email


@dataclass(frozen=True, slots=True)
class OutbidMail:
    name: str
    title: str
    new_amount: int
    url: str

    def build(self) -> Email:
        return (
            Email()
            .subject(f"You were outbid on {self.title}")
            .text_view(
                "mail/outbid.txt",
                {
                    "name": self.name,
                    "title": self.title,
                    "new_amount": number.cents(self.new_amount),
                    "url": self.url,
                },
            )
        )


@dataclass(frozen=True, slots=True)
class WonMail:
    name: str
    title: str
    amount: int

    def build(self) -> Email:
        return (
            Email()
            .subject(f"You won {self.title}!")
            .text_view(
                "mail/won.txt",
                {"name": self.name, "title": self.title, "amount": number.cents(self.amount)},
            )
        )


@dataclass(frozen=True, slots=True)
class SoldMail:
    name: str
    title: str
    amount: int | None

    def build(self) -> Email:
        return (
            Email()
            .subject(f"Your auction {self.title} has closed")
            .text_view(
                "mail/sold.txt",
                {
                    "name": self.name,
                    "title": self.title,
                    "amount": number.cents(self.amount) if self.amount else "",
                },
            )
        )
