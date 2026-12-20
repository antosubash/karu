"""Command protocol and injectable Rich ConsoleContext for Karu CLI commands."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from rich.cells import cell_len
from rich.console import Console as RichConsole
from rich.table import Table
from rich.text import Text

type InputFn = Callable[[str], str]
type ChoicesFn = Callable[[str], Sequence[str]]
type SearchFn = Callable[[str, ChoicesFn], str]

__all__ = ["ChoicesFn", "Command", "ConsoleContext", "InputFn", "Isolation", "SearchFn"]

_TRUE_ANSWERS = frozenset({"y", "yes", "true", "1"})
_FALSE_ANSWERS = frozenset({"n", "no", "false", "0"})


@runtime_checkable
class Command(Protocol):
    """Contract implemented by all Karu console commands.

    Optional: set ``with_ticks = True`` (or define ``with_ticks(ctx) -> bool``) on a long-running
    command to run the app's registered ticks while it executes. One-off commands do not run ticks.
    ``Registrar.on_startup`` hooks run for every command except those that set
    ``with_startup_hooks = False`` (or a ``(ctx) -> bool``): the schema/introspection built-ins
    (``migrate*``, ``schema:dump``, ``make:*``, ``route:list``, ``event:list``,
    ``schedule:list``, ``vendor:publish``) do, so hooks may use tables ``migrate`` creates.
    ``tick_process = "name"`` sets the process kind used by ``Tick.processes`` (default: the
    command name; ``queue:work`` is ``"queue"``, ``schedule:work`` is ``"schedule"``).
    """

    name: str
    description: str

    async def handle(self, c: ConsoleContext) -> int: ...


@runtime_checkable
class Isolation(Protocol):
    """Optional contract configuring distributed lock behavior for --isolated commands."""

    def isolation_lock_name(self, c: ConsoleContext) -> str: ...

    def isolation_expires_after(self) -> float: ...


@dataclass(slots=True)
class ConsoleContext:
    """Injectable I/O and environment context passed into Command.handle()."""

    app: Any = None
    console: RichConsole = field(default_factory=RichConsole)
    args: tuple[str, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)
    commands: dict[str, Command] = field(default_factory=dict)
    input_fn: InputFn | None = None
    search_fn: SearchFn | None = None
    env_name: str = "production"
    force: bool = False

    def echo(self, message: str = "") -> None:
        self.console.print(message, markup=False)

    def echo_raw(self, message: str) -> None:
        self.console.print(
            message, markup=False, highlight=False, soft_wrap=True, crop=False, overflow="ignore"
        )

    def info(self, message: str) -> None:
        self.console.print(f"[green]INFO[/green] {message}")

    def warning(self, message: str) -> None:
        self.console.print(f"[yellow]WARN[/yellow] {message}")

    def error(self, message: str) -> None:
        self.console.print(f"[red]ERROR[/red] {message}")

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        *,
        title: str | None = None,
        no_wrap_columns: Collection[str] = (),
    ) -> None:
        header_strs = [str(col) for col in headers]
        row_strs = [[str(cell) for cell in row] for row in rows]
        grid = Table(
            title=Text(str(title)) if title is not None else None,
            show_header=True,
            header_style="bold",
        )
        no_wrap_set = set(no_wrap_columns)
        for col in header_strs:
            grid.add_column(Text(col), no_wrap=col in no_wrap_set)
        for row in row_strs:
            grid.add_row(*(Text(cell) for cell in row))
        if no_wrap_set and row_strs:

            def _cell_width(value: str) -> int:
                return max((cell_len(line) for line in value.splitlines()), default=0)

            needed = (
                sum(
                    max(_cell_width(h), *(_cell_width(r[i]) for r in row_strs))
                    for i, h in enumerate(header_strs)
                )
                + 3 * len(header_strs)
                + 1
            )
            if needed > self.console.width:
                opts = self.console.options.update_width(needed)
                for line in self.console.render_lines(grid, opts, pad=False):
                    text = "".join(seg.text for seg in line)
                    self.console.print(
                        text, markup=False, highlight=False, crop=False, soft_wrap=True
                    )
                return
        self.console.print(grid)

    def _read_input(self, prompt: str) -> str:
        reader = self.input_fn if self.input_fn is not None else input
        return reader(prompt)

    def ask(self, prompt: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        answer = self._read_input(f"{prompt}{suffix}: ").strip()
        return answer if answer else default

    def confirm(self, prompt: str, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        answer = self._read_input(f"{prompt} [{hint}]: ").strip().lower()
        if not answer:
            return default
        if answer in _TRUE_ANSWERS:
            return True
        if answer in _FALSE_ANSWERS:
            return False
        return default

    def confirm_to_proceed(
        self,
        message: str = "Application is in production. Do you really wish to run this command?",
    ) -> bool:
        """Auto-proceed outside production or when --force is set; otherwise prompt."""
        if self.force or self.env_name.strip().lower() != "production":
            return True
        confirmed = self.confirm(message, default=False)
        if not confirmed:
            self.warning("Command cancelled.")
        return confirmed

    def search(self, prompt: str, choices_fn: ChoicesFn) -> str:
        """Prompt dynamically using choices_fn(query) or delegate to injected search_fn."""
        if self.search_fn is not None:
            return self.search_fn(prompt, choices_fn)
        query = self._read_input(f"{prompt} (search): ").strip()
        choices = list(choices_fn(query))
        if not choices:
            raise ValueError(f"No choices matched query {query!r}.")
        if len(choices) == 1:
            return choices[0]
        for idx, item in enumerate(choices, start=1):
            self.echo(f"  {idx}. {item}")
        raw = self._read_input("Select number: ").strip()
        try:
            pos = int(raw) - 1
        except ValueError as exc:
            raise ValueError(f"Invalid selection: {raw!r}.") from exc
        if pos < 0 or pos >= len(choices):
            raise ValueError(f"Selection {raw!r} is out of range.")
        return choices[pos]
