"""Command protocol and injectable Rich ConsoleContext for Karu CLI commands."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast, runtime_checkable

from rich.cells import cell_len
from rich.console import Console as RichConsole
from rich.console import RenderableType
from rich.table import Table
from rich.text import Text

from karu.config.env import is_production_env

type InputFn = Callable[[str], str]
type ChoicesFn = Callable[[str], Sequence[str]]
type SearchFn = Callable[[str, ChoicesFn], str]
type Cell = str | Text | RenderableType | object

__all__ = ["Cell", "ChoicesFn", "Command", "ConsoleContext", "InputFn", "Isolation", "SearchFn"]

_TRUE_ANSWERS = frozenset({"y", "yes", "true", "1"})
_FALSE_ANSWERS = frozenset({"n", "no", "false", "0"})


def _plain(cell: object) -> str:
    return cell.plain if isinstance(cell, Text) else str(cell)


def _renderable(cell: object, markup: bool) -> RenderableType:
    if isinstance(cell, str):
        return Text.from_markup(cell) if markup else Text(cell)
    if isinstance(cell, Text) or hasattr(cell, "__rich_console__") or hasattr(cell, "__rich__"):
        return cast("RenderableType", cell)
    return Text(str(cell))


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

    Options are validated before ``handle`` runs: the accepted ``--names`` are
    ``accepted_options`` (an iterable of names without dashes) when declared, else every
    ``--flag`` / ``-f`` spelled in ``usage``. Options that take a value are accepted too:
    those shown with one in ``usage`` (``--limit=<n>``) or listed in ``value_options``.
    An unknown option fails with a did-you-mean hint (exit 1). Commands with neither
    ``accepted_options`` nor ``usage`` accept any option; set ``accepted_options = None`` to opt
    out explicitly. ``--force``, ``--isolated``, ``--show`` and ``--help`` are always accepted.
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
    non_interactive: bool = False

    def echo(self, message: str = "") -> None:
        self.console.print(message, markup=False, emoji=False)

    def echo_raw(self, message: str) -> None:
        self.console.print(
            message,
            markup=False,
            emoji=False,
            highlight=False,
            soft_wrap=True,
            crop=False,
            overflow="ignore",
        )

    def _labelled(self, label: str, style: str, message: str, markup: bool) -> None:
        # Messages are plain text by default (user data containing "[...]" is never
        # interpreted); pass markup=True to opt in. soft_wrap keeps long paths copyable.
        body = Text.from_markup(message) if markup else Text(message)
        line = Text.assemble((label, style), " ", body)
        self.console.print(line, soft_wrap=True, highlight=False)

    def info(self, message: str, *, markup: bool = False) -> None:
        self._labelled("INFO", "green", message, markup)

    def warning(self, message: str, *, markup: bool = False) -> None:
        self._labelled("WARN", "yellow", message, markup)

    def error(self, message: str, *, markup: bool = False) -> None:
        self._labelled("ERROR", "red", message, markup)

    def table(
        self,
        headers: Sequence[Cell],
        rows: Sequence[Sequence[Cell]],
        *,
        title: str | None = None,
        no_wrap_columns: Collection[str] = (),
        markup: bool = False,
    ) -> None:
        """Render a table. ``str`` cells are plain text (``markup=True`` interprets Rich
        markup in them); ``rich.text.Text`` and other renderables are rendered as given."""
        header_strs = [_plain(col) for col in headers]
        row_strs = [[_plain(cell) for cell in row] for row in rows]
        grid = Table(
            title=Text(str(title)) if title is not None else None,
            show_header=True,
            header_style="bold",
        )
        no_wrap_set = set(no_wrap_columns)
        for col, label in zip(headers, header_strs, strict=True):
            grid.add_column(_renderable(col, markup), no_wrap=label in no_wrap_set)
        for row in rows:
            grid.add_row(*(_renderable(cell, markup) for cell in row))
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
                    self.echo_raw(text)
                return
        self.console.print(grid)

    def _read_input(self, prompt: str) -> str | None:
        """Read one answer; ``None`` when stdin is closed or not interactive (EOF)."""
        reader = self.input_fn if self.input_fn is not None else input
        try:
            return reader(prompt)
        except EOFError:
            self.console.print("", markup=False)
            return None

    def ask(self, prompt: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        raw = self._read_input(f"{prompt}{suffix}: ")
        answer = raw.strip() if raw is not None else ""
        return answer if answer else default

    def confirm(self, prompt: str, default: bool = False) -> bool:
        """Ask a yes/no question; EOF (no TTY, ``</dev/null``) answers with ``default``."""
        hint = "Y/n" if default else "y/N"
        raw = self._read_input(f"{prompt} [{hint}]: ")
        if raw is None:
            self.non_interactive = True
            return default
        answer = raw.strip().lower()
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
        if self.force or not is_production_env(self.env_name):
            return True
        confirmed = self.confirm(message, default=False)
        if not confirmed:
            if self.non_interactive:
                self.warning("Command cancelled: no interactive input. Re-run with --force.")
            else:
                self.warning("Command cancelled.")
        return confirmed

    def search(self, prompt: str, choices_fn: ChoicesFn) -> str:
        """Prompt dynamically using choices_fn(query) or delegate to injected search_fn."""
        if self.search_fn is not None:
            return self.search_fn(prompt, choices_fn)
        query = (self._read_input(f"{prompt} (search): ") or "").strip()
        choices = list(choices_fn(query))
        if not choices:
            raise ValueError(f"No choices matched query {query!r}.")
        if len(choices) == 1:
            return choices[0]
        for idx, item in enumerate(choices, start=1):
            self.echo(f"  {idx}. {item}")
        raw = (self._read_input("Select number: ") or "").strip()
        try:
            pos = int(raw) - 1
        except ValueError as exc:
            raise ValueError(f"Invalid selection: {raw!r}.") from exc
        if pos < 0 or pos >= len(choices):
            raise ValueError(f"Selection {raw!r} is out of range.")
        return choices[pos]
