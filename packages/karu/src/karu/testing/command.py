"""In-process CLI command tester capturing Rich output and queued prompt answers."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from io import StringIO
from typing import Any, Self

from rich.console import Console as RichConsole

from karu.console.command import ChoicesFn
from karu.console.runner import Console

__all__ = ["CommandResult", "CommandTester"]


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Captured exit code and plain-text output from CommandTester.run()."""

    exit_code: int
    output: str

    def assert_success(self) -> Self:
        """Assert the command exited with code 0 and return self."""
        if self.exit_code != 0:
            raise AssertionError(
                f"Expected command exit code 0, got {self.exit_code}. Output:\n{self.output}"
            )
        return self


class CommandTester:
    """Executes Karu console commands with deterministic prompt and search answers."""

    def __init__(self, app: Any = None, *, env_name: str | None = None) -> None:
        self._app = app
        self._env_name = env_name
        self._answers: deque[str] = deque()
        self._search_answers: deque[str] = deque()

    def answer(self, *values: str) -> Self:
        self._answers.extend(values)
        return self

    def answer_search(self, *values: str) -> Self:
        self._search_answers.extend(values)
        return self

    def _next_answer(self, prompt: str) -> str:
        if not self._answers:
            raise AssertionError(f"Command prompted {prompt!r} with no queued answer.")
        return self._answers.popleft()

    def _next_search_answer(self, prompt: str, choices_fn: ChoicesFn) -> str:
        if not self._search_answers:
            raise AssertionError(f"Command searched {prompt!r} with no queued search answer.")
        selected = self._search_answers.popleft()
        matches = list(choices_fn(selected))
        if not matches:
            raise AssertionError(
                f"Search answer {selected!r} for prompt {prompt!r} matched no choices."
            )
        if selected in matches:
            return selected
        if len(matches) == 1:
            return matches[0]
        raise AssertionError(
            f"Search answer {selected!r} for prompt {prompt!r} is ambiguous; "
            f"matched multiple choices: {matches!r}."
        )

    async def run(self, name: str, *args: str, enter_app: bool = False) -> CommandResult:
        buffer = StringIO()
        rich_console = RichConsole(
            file=buffer,
            force_terminal=False,
            no_color=True,
            width=120,
        )
        commands = getattr(self._app, "commands", ()) if self._app is not None else ()
        runner = Console(
            app=self._app,
            commands=commands,
            console=rich_console,
            input_fn=self._next_answer,
            search_fn=self._next_search_answer,
            env_name=self._env_name,
        )
        exit_code = await runner.arun((name, *args), enter_app=enter_app)
        return CommandResult(exit_code=exit_code, output=buffer.getvalue())
