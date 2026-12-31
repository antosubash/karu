"""Console command watcher capturing ``CommandFinished`` events."""

from __future__ import annotations

from karu.console import CommandFinished

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_command_finished"]


def on_command_finished(event: CommandFinished) -> None:
    """Record a finished CLI command (excluding ``monitor:*`` maintenance commands)."""
    if is_recording_paused() or event.command.startswith("monitor:"):
        return
    batch = ensure_batch()
    if batch is None:
        return
    failed = event.exit_code != 0
    tags = [f"command:{event.command}"]
    if failed:
        tags.append("error")
    batch.add(
        PendingEntry(
            type="command",
            summary=event.command,
            status="failed" if failed else "ok",
            duration_ms=event.duration_ms,
            family_hash=family_hash_of("command", event.command),
            tags=tags,
            is_error=failed,
            content={
                "command": event.command,
                "exit_code": event.exit_code,
                "duration_ms": event.duration_ms,
            },
        )
    )
