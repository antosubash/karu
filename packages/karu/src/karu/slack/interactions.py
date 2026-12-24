"""Slack interactive payload parsing, action protocol, and action router."""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from karu._internal.outbound import validate_https_url
from karu._internal.scope import require_app
from karu.slack.types import SlackError

__all__ = [
    "SlackAction",
    "SlackInteraction",
    "SlackInteractionJob",
    "SlackInteractionRouter",
]


def _nested_str(data: Mapping[str, Any], key: str, subkey: str) -> str:
    inner = data.get(key)
    if isinstance(inner, Mapping):
        val = inner.get(subkey)
        if val is not None:
            return str(val)
    return ""


@dataclass(frozen=True, slots=True)
class SlackInteraction:
    """Normalized Slack interactive action payload (block_actions, shortcuts, views)."""

    type: str
    action_id: str
    trigger_id: str
    user_id: str
    channel_id: str
    team_id: str
    response_url: str | None
    value: str | None
    payload: Mapping[str, Any]

    @classmethod
    def from_form_payload(
        cls,
        raw_json: str | bytes | Mapping[str, Any],
        *,
        allow_http_for_testing: bool = False,
    ) -> SlackInteraction:
        """Parse a Slack form ``payload`` JSON string (or dict) and validate ``response_url``."""
        if isinstance(raw_json, (str, bytes)):
            try:
                parsed = json.loads(raw_json)
            except (TypeError, ValueError) as exc:
                raise SlackError("Slack interaction payload is not valid JSON.") from exc
        elif isinstance(raw_json, Mapping):
            parsed = dict(raw_json)
        else:
            raise SlackError("Slack interaction payload must be a JSON string, bytes, or mapping.")

        if not isinstance(parsed, dict):
            raise SlackError("Slack interaction payload must be a JSON object.")

        interaction_type = str(parsed.get("type") or "").strip()
        if not interaction_type:
            raise SlackError("Slack interaction payload is missing 'type'.")

        first_action: Mapping[str, Any] = {}
        actions = parsed.get("actions")
        if isinstance(actions, list) and actions and isinstance(actions[0], Mapping):
            first_action = actions[0]

        action_id = str(
            first_action.get("action_id")
            or parsed.get("callback_id")
            or _nested_str(parsed, "view", "callback_id")
            or ""
        ).strip()
        raw_value = first_action.get("value")
        value = str(raw_value) if raw_value is not None else None

        raw_response_url = parsed.get("response_url")
        response_url: str | None = None
        if isinstance(raw_response_url, str) and raw_response_url.strip():
            response_url = validate_https_url(
                raw_response_url,
                label="SlackInteraction.response_url",
                allow_http=allow_http_for_testing,
            )

        return cls(
            type=interaction_type,
            action_id=action_id,
            trigger_id=str(parsed.get("trigger_id") or ""),
            user_id=_nested_str(parsed, "user", "id"),
            channel_id=_nested_str(parsed, "channel", "id"),
            team_id=_nested_str(parsed, "team", "id"),
            response_url=response_url,
            value=value,
            payload=parsed,
        )


@runtime_checkable
class SlackAction(Protocol):
    """Handler protocol for a named Slack interactive action."""

    action_id: str

    async def handle(self, interaction: SlackInteraction, /) -> Any: ...


@dataclass(slots=True)
class SlackInteractionJob:
    """JSON-safe queue job for deferred Slack interactive action dispatch."""

    __karu_job_name__ = "karu.slack.interaction"
    queue = "default"

    action_id: str
    payload: dict[str, Any]
    router: SlackInteractionRouter | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )

    def to_payload(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "payload": dict(self.payload),
        }

    async def handle(self) -> None:
        router = self.router
        if router is None:
            app = require_app("karu.slack.interaction")
            router = getattr(getattr(app, "slack", None), "interaction_router", None)
        if router is None:
            raise SlackError(
                f"SlackInteractionJob for {self.action_id!r} has no bound SlackInteractionRouter."
            )
        interaction = SlackInteraction.from_form_payload(self.payload)
        await router.dispatch(interaction, queued=False)


class SlackInteractionRouter:
    """Registry and dispatcher mapping Slack ``action_id`` values to handlers."""

    def __init__(self, app: Any = None, *, queue: str | None = None) -> None:
        self._app = app
        self._queue = queue
        self._handlers: dict[str, SlackAction | Callable[[SlackInteraction], Any]] = {}
        if app is not None and hasattr(app, "slack"):
            app.slack.set_interaction_router(self)

    def register(
        self,
        action_or_id: SlackAction | str,
        handler: Callable[[SlackInteraction], Any] | None = None,
    ) -> SlackInteractionRouter:
        """Register a ``SlackAction`` instance or ``(action_id, handler)`` callable."""
        if isinstance(action_or_id, str):
            action_id = action_or_id.strip()
            if not action_id:
                raise ValueError("Slack interaction action_id must be non-empty.")
            if handler is None or not callable(handler):
                raise TypeError(
                    "SlackInteractionRouter.register(action_id, handler) requires a callable."
                )
            self._handlers[action_id] = handler
            return self

        if not isinstance(action_or_id, SlackAction):
            raise TypeError(
                "SlackInteractionRouter.register() expects a SlackAction or (action_id, callable)."
            )
        action_id = str(action_or_id.action_id).strip()
        if not action_id:
            raise ValueError("SlackAction.action_id must be non-empty.")
        self._handlers[action_id] = action_or_id
        return self

    def has(self, action_id: str) -> bool:
        return action_id in self._handlers

    def action_ids(self) -> tuple[str, ...]:
        return tuple(self._handlers)

    async def dispatch(
        self,
        interaction: SlackInteraction,
        *,
        queued: bool = False,
        queue: str | None = None,
    ) -> Any:
        """Dispatch ``interaction`` to its registered handler (inline or queued)."""
        handler = self._handlers.get(interaction.action_id)
        if handler is None:
            raise SlackError(
                f"No Slack interaction handler registered for action_id={interaction.action_id!r}."
            )
        if queued:
            app = self._app if self._app is not None else require_app("SlackInteractionRouter")
            if hasattr(app, "slack"):
                app.slack.set_interaction_router(self)
            queue_mgr = app.queue
            if not queue_mgr.registry.is_registered(SlackInteractionJob.__karu_job_name__):
                queue_mgr.register_job(SlackInteractionJob)
            job = SlackInteractionJob(
                action_id=interaction.action_id,
                payload=dict(interaction.payload),
                router=self,
            )
            return await queue_mgr.dispatch(job, queue=queue or self._queue)

        if isinstance(handler, SlackAction):
            result = handler.handle(interaction)
        else:
            result = handler(interaction)
        return await result if inspect.isawaitable(result) else result
