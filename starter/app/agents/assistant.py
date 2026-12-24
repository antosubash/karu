"""The assistant behind the chat page: a plain Pydantic AI agent that can read the notes."""

from __future__ import annotations

from pydantic_ai import Agent

from app.models import Note
from karu import ai, model

assistant = Agent(
    name="assistant",
    capabilities=[ai.Karu()],
    instructions=(
        "You are the assistant of a small note-taking app. Answer briefly. "
        "Look at the notes with list_notes before you say anything about them."
    ),
)


@assistant.tool_plain
async def list_notes() -> list[str]:
    """The titles and texts of the ten newest notes."""
    notes = await model.query(Note).order_by("id", "desc").limit(10).get()
    return [f"{note.title}: {note.body or ''}" for note in notes]
