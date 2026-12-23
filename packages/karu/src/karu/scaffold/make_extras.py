"""Additional ``make:*`` code generators (notification, workflow, mail, policy)."""

from __future__ import annotations

from karu.console.command import ConsoleContext
from karu.scaffold._make_base import class_name, snake_case, target_dir, write_new_file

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

from karu.auth import Decision, allow, deny


class {name}:
    """Fail-closed authorization checks for {resource}."""

    def view(self, user: Any, resource: Any) -> Decision:
        del user, resource
        return allow()

    def create(self, user: Any) -> Decision:
        return allow() if user is not None else deny()

    def update(self, user: Any, resource: Any) -> Decision:
        owner_id = getattr(resource, "user_id", None)
        user_id = getattr(user, "id", None)
        if owner_id is not None and owner_id == user_id:
            return allow()
        return deny("You do not own this {resource}.")

    def delete(self, user: Any, resource: Any) -> Decision:
        return self.update(user, resource)
'''


class _ExtraMakeBase:
    """Shared handler for one-file generators under ``app/<subdir>``."""

    name = ""
    with_startup_hooks = False
    description = ""
    usage = ""
    directory = ""

    def render(self, name: str, snake: str) -> str:
        raise NotImplementedError

    def hint(self, name: str, snake: str) -> str | None:
        del name, snake
        return None

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c, self.usage)
        if name is None:
            return 1
        snake = snake_case(name)
        path = target_dir(c, self.directory) / f"{snake}.py"
        if not write_new_file(c, path, self.render(name, snake), package=True):
            return 1
        hint = self.hint(name, snake)
        if hint:
            c.info(hint)
        return 0


class MakeNotificationCommand(_ExtraMakeBase):
    """Generate a multi-channel Notification class under app/notifications."""

    name = "make:notification"
    description = "Create a Notification class under app/notifications."
    usage = "make:notification <Name> [--dir=<path>]"
    directory = "app/notifications"

    def render(self, name: str, snake: str) -> str:
        title = snake.replace("_", " ").title()
        return _NOTIFICATION_STUB.format(name=name, snake=snake, title=title)


class MakeWorkflowCommand(_ExtraMakeBase):
    """Generate a durable Workflow class under app/workflows."""

    name = "make:workflow"
    description = "Create a durable Workflow class under app/workflows."
    usage = "make:workflow <Name> [--dir=<path>]"
    directory = "app/workflows"

    def render(self, name: str, snake: str) -> str:
        return _WORKFLOW_STUB.format(name=name, snake=snake.removesuffix("_workflow") or snake)

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(workflows=({name},)) (from app.workflows.{snake} import {name})"
        )


class MakeMailCommand(_ExtraMakeBase):
    """Generate a Mailable class under app/mail."""

    name = "make:mail"
    description = "Create a Mailable class under app/mail."
    usage = "make:mail <Name> [--dir=<path>]"
    directory = "app/mail"

    def render(self, name: str, snake: str) -> str:
        title = snake.replace("_", " ").title()
        return _MAIL_STUB.format(name=name, title=title)


class MakePolicyCommand(_ExtraMakeBase):
    """Generate an authorization Policy class under app/policies."""

    name = "make:policy"
    description = "Create an authorization Policy class under app/policies."
    usage = "make:policy <Name> [--dir=<path>]"
    directory = "app/policies"

    def render(self, name: str, snake: str) -> str:
        resource = snake.removesuffix("_policy").replace("_", " ") or snake
        return _POLICY_STUB.format(name=name, resource=resource)
