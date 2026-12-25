"""Model factories for the Karu starter application."""

from app.database.factories.note_factory import NoteFactory
from app.database.factories.user_factory import UserFactory

__all__ = ["NoteFactory", "UserFactory"]
