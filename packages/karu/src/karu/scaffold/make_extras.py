"""Additional ``make:*`` code generators (notification, workflow, mail, policy)."""

from __future__ import annotations

from karu.console.command import ConsoleContext
from karu.scaffold._make_base import SimpleMake

__all__ = [
    "MakeMailCommand",
    "MakeNotificationCommand",
    "MakePolicyCommand",
    "MakeWorkflowCommand",
]

_NOTIFICATION_STUB = '''"""{name} notification."""

from __future__ import annotations

from typing import Any

from karu.mail import Email
from karu.notification import Notification


class {name}(Notification):
    """Multi-channel notification sent via ``await karu.notification.send(user, {name}())``."""

    def via(self, notifiable: Any) -> tuple[str, ...]:
        del notifiable
        return ("mail", "database")

    def to_mail(self, notifiable: Any) -> Email:
        del notifiable
        return Email().subject("{title}").text("Hello from {name}.")

    def to_database(self, notifiable: Any) -> dict[str, Any]:
        del notifiable
        return {{"type": "{snake}", "message": "{title}"}}
'''

_WORKFLOW_STUB = '''"""{name} durable workflow."""

from __future__ import annotations

from typing import Any

from karu.workflow import Workflow, WorkflowContext


class {name}(Workflow):
    """Register in app/bootstrap.py: ``Options(workflows=({name},))``."""

    name = "{snake}"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
        result = await ctx.step("process", lambda: {{"received": payload}})
        return {{"status": "completed", "result": result}}
'''

_MAIL_STUB = '''"""{name} mailable."""

from __future__ import annotations

from dataclasses import dataclass

from karu.mail import Email


@dataclass(frozen=True, slots=True)
class {name}:
    """Send via ``await app.mail.to(recipient).send({name}())``."""

    subject: str = "{title}"

    def build(self) -> Email:
        return Email().subject(self.subject).text("Hello from {name}.")
'''

_POLICY_STUB = '''"""{name} authorization policy."""

from __future__ import annotations

from typing import Any

from karu.auth import Ability, Decision, allow, deny


def _owns_{resource_slug}(user: Any, resource: Any) -> Decision:
    owner_id = getattr(resource, "user_id", None)
    user_id = getattr(user, "id", None)
    if owner_id is not None and owner_id == user_id:
        return allow()
    return deny("You do not own this {resource}.")


def _can_create_{resource_slug}(user: Any) -> Decision:
    return allow() if user is not None else deny()


class {name}:
    """Fail-closed authorization abilities for {resource}.

    Usage: ``await karu.auth.authorize({name}.update, resource)``.
    """

    view = Ability(_owns_{resource_slug}, name="{resource_slug}.view")
    create = Ability(_can_create_{resource_slug}, name="{resource_slug}.create")
    update = Ability(_owns_{resource_slug}, name="{resource_slug}.update")
    delete = Ability(_owns_{resource_slug}, name="{resource_slug}.delete")
'''


class MakeNotificationCommand(SimpleMake):
    """Generate a multi-channel Notification class under app/notifications."""

    name = "make:notification"
    description = "Create a Notification class under app/notifications."
    usage = "make:notification <Name> [--dir=<path>]"
    directory = "app/notifications"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        title = snake.replace("_", " ").title()
        return _NOTIFICATION_STUB.format(name=name, snake=snake, title=title)


class MakeWorkflowCommand(SimpleMake):
    """Generate a durable Workflow class under app/workflows."""

    name = "make:workflow"
    description = "Create a durable Workflow class under app/workflows."
    usage = "make:workflow <Name> [--dir=<path>]"
    directory = "app/workflows"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _WORKFLOW_STUB.format(name=name, snake=snake.removesuffix("_workflow") or snake)

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(workflows=({name},)) (from app.workflows.{snake} import {name})"
        )


class MakeMailCommand(SimpleMake):
    """Generate a Mailable class under app/mail."""

    name = "make:mail"
    description = "Create a Mailable class under app/mail."
    usage = "make:mail <Name> [--dir=<path>]"
    directory = "app/mail"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        title = snake.replace("_", " ").title()
        return _MAIL_STUB.format(name=name, title=title)


class MakePolicyCommand(SimpleMake):
    """Generate an authorization Policy class under app/policies."""

    name = "make:policy"
    description = "Create an authorization Policy class under app/policies."
    usage = "make:policy <Name> [--dir=<path>]"
    directory = "app/policies"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        resource_slug = snake.removesuffix("_policy") or snake
        resource = resource_slug.replace("_", " ")
        return _POLICY_STUB.format(name=name, resource=resource, resource_slug=resource_slug)
