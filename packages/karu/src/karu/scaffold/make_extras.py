"""Additional ``make:*`` code generators (notification, workflow, mail, policy)."""

from __future__ import annotations

import ast
from importlib.util import find_spec
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu.console.command import ConsoleContext
from karu.scaffold import _stubs
from karu.scaffold._make_base import SimpleMake, import_path, module_defining, snake_case
from karu.scaffold._make_migration import add_table_migration

__all__ = [
    "MakeAgentCommand",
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
    """Sent with ``await notification.send(user, {name}())``."""

    def via(self, notifiable: object) -> tuple[str, ...]:
        del notifiable
        return ("mail", "database")

    def to_mail(self, notifiable: object) -> Email:
        del notifiable
        email = Email().subject("{title}")
        return email.text("Say what happened.")

    def to_database(self, notifiable: object) -> dict[str, Any]:
        del notifiable
        return {{"message": "{title}"}}
'''

_WORKFLOW_STUB = '''"""{name} durable workflow."""

from __future__ import annotations

from typing import Any

from karu.workflow import Workflow, WorkflowContext


class {name}(Workflow):
    """Listed in `WORKFLOWS`; its steps must be safe to repeat."""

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
        return Email().subject(self.subject).text("Say what happened.")
'''

_POLICY_STUB = '''"""Who may do what with {article} {resource}. A guest never may."""

from __future__ import annotations

from karu import auth

{imports}


def _may_change(user: User, {target}: {model}) -> bool:
    """Nobody, until you say who{example}"""
    del user, {target}
    return False


class {name}:
    """Check one with ``await auth.authorize({name}.update, {target})``."""

    update = auth.Ability(_may_change, user_type=User, name="{module}.update")
    delete = auth.Ability(_may_change, user_type=User, name="{module}.delete")
'''


_AGENT_STUB = '''"""The {title} agent."""

from __future__ import annotations

from karu import ai
from pydantic_ai import Agent

{snake} = Agent(
    name="{snake}",
    capabilities=[ai.Karu()],
    instructions="Say what the agent is for. Answer briefly.",
)
'''


_AI_SETTING = "# The model that app/agents uses, as provider:model. Set it in .env.\nAI_MODEL=\n"


class MakeAgentCommand(SimpleMake):
    """Generate a Pydantic AI agent under app/agents."""

    name = "make:agent"
    description = "Create an AI agent under app/agents."
    directory = "app/agents"

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        del c, name
        if find_spec("pydantic_ai") is None:
            return "Agents need Pydantic AI: run uv add 'karu[ai]' first."
        return None

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c, name
        return _AGENT_STUB.format(title=snake.replace("_", " "), snake=snake)

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        """Name the setting that agents need in ``.env.example``. The hint is still shown."""
        del path, name
        example = resolve_app_root(c.app) / ".env.example"
        text = example.read_text(encoding="utf-8") if example.is_file() else ""
        if text and "AI_MODEL" not in text:
            example.write_text(f"{text.rstrip()}\n\n{_AI_SETTING}", encoding="utf-8")
            c.info("Added AI_MODEL to .env.example")
        return False

    def hint(self, name: str, snake: str) -> str:
        del name
        return (
            f"Set AI_MODEL in .env, then: result = await {snake}.run(...). To save chats, add "
            "conversations_migration() from karu.ai to MIGRATIONS."
        )


class MakeNotificationCommand(SimpleMake):
    """Generate a multi-channel Notification class under app/notifications."""

    name = "make:notification"
    description = "Create a Notification class under app/notifications."
    directory = "app/notifications"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _NOTIFICATION_STUB.format(name=name, title=snake.replace("_", " ").capitalize())

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        """Nothing lists a notification; the database channel it uses needs its table."""
        if path.parent.resolve() == self.default_dir(resolve_app_root(c.app)).resolve():
            add_table_migration(
                c, "karu.notification", "create_notifications_table", "notifications_migration"
            )
        else:
            c.info(
                "For the database channel, add notifications_migration() from karu.notification "
                "to MIGRATIONS, unless the app has it."
            )
        return False


_WORKFLOW_NEEDS = (
    "To sleep, workflows need queue:work and QUEUE_DRIVER=redis, or database with a migration "
    "that calls create_queue_tables(schema) from karu.queue."
)


class MakeWorkflowCommand(SimpleMake):
    """Generate a durable Workflow class under app/workflows."""

    name = "make:workflow"
    description = "Create a durable Workflow class under app/workflows."
    directory = "app/workflows"
    registry = "WORKFLOWS"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _WORKFLOW_STUB.format(name=name, snake=snake)

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        root = resolve_app_root(c.app)
        init = path.parent / "__init__.py"
        if path.parent.resolve() == self.default_dir(root).resolve() and not init.read_bytes():
            init.write_text(_stubs.WORKFLOWS_INIT, encoding="utf-8")
        if path.parent.resolve() == self.default_dir(root).resolve():
            add_table_migration(c, "karu.workflow", "create_workflow_tables", "workflows_migration")
        else:
            c.info(
                "Workflows need their tables: add workflows_migration() from karu.workflow to "
                "MIGRATIONS, unless the app has it."
            )
        if not super().register(c, path, name):
            return False
        bootstrap = root / "app" / "bootstrap.py"
        if bootstrap.is_file() and "WORKFLOWS" not in bootstrap.read_text(encoding="utf-8"):
            c.info(
                "Pass the tuple once, in app/bootstrap.py: Options(workflows=WORKFLOWS) "
                "(from app.workflows import WORKFLOWS)"
            )
            c.info(_WORKFLOW_NEEDS)
        return True

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(workflows=({name},)) (from app.workflows.{snake} import {name})"
            f"\n{_WORKFLOW_NEEDS}"
        )


class MakeMailCommand(SimpleMake):
    """Generate a Mailable class under app/mails."""

    name = "make:mail"
    description = "Create a Mailable class under app/mails."
    directory = "app/mails"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        title = snake.replace("_", " ").capitalize()
        return _MAIL_STUB.format(name=name, title=title)


class MakePolicyCommand(SimpleMake):
    """Generate the policy of a model, next to that model."""

    name = "make:policy"
    description = "Create a model's authorization policy under app/models."
    directory = "app/models"

    def full_name(self, name: str) -> str:
        return f"{name.removesuffix('Policy') or name}Policy"

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        for needed in (name.removesuffix("Policy"), "User"):
            if module_defining(self._models(c), needed) is None:
                return f"A policy needs the {needed} model. Create it first: make:model {needed}"
        return None

    def _models(self, c: ConsoleContext) -> Path:
        return resolve_app_root(c.app) / "app" / "models"

    def _example(self, c: ConsoleContext, model: str, module: str, about_user: bool) -> str:
        if about_user:
            return ", e.g. ``other.id == user.id``."
        if self._is_team_owned(c, model):
            # A team's row has no owner: what a member may do is what their role says.
            use = f'``team_can("{module}.update")``'
            return f".\n\n    For what a role in the team allows, use {use} of karu_teams.\n    "
        return f", e.g. ``{module}.user_id == user.id``."

    def _is_team_owned(self, c: ConsoleContext, model: str) -> bool:
        module = module_defining(self._models(c), model)
        if module is None:
            return False
        tree = ast.parse((self._models(c) / f"{module}.py").read_text(encoding="utf-8"))
        return any(
            isinstance(node, ast.ClassDef)
            and node.name == model
            and any(ast.unparse(base).endswith("TeamOwned") for base in node.bases)
            for node in tree.body
        )

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        module, model = snake.removesuffix("_policy"), name.removesuffix("Policy")
        about_user = model == "User"  # what may one user do with another user?
        target = "other" if about_user else module
        modules: dict[str, set[str]] = {}
        for needed in (model, "User"):
            found = module_defining(self._models(c), needed)
            path = import_path("app.models", found or snake_case(needed))
            modules.setdefault(path, set()).add(needed)
        imports = [
            f"from {path} import {', '.join(sorted(names))}"
            for path, names in sorted(modules.items())
        ]
        return _POLICY_STUB.format(
            name=name,
            model=model,
            module=module,
            imports="\n".join(imports),
            target=target,
            example=self._example(c, model, module, about_user),
            resource=module.replace("_", " "),
            # "a user", "a unit": there the u sounds like "you".
            article="an" if module[0] in "aeiou" and not module.startswith(("us", "uni")) else "a",
        )
