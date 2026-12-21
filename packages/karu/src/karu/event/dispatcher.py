"""In-process event dispatcher with mute contexts, queued hook, and instance interceptor."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import Any

from karu._internal.scope import after_commit as schedule_after_commit
from karu._internal.scope import current_tx, require_app

type Listener = Callable[[Any], Awaitable[Any] | Any]
type QueueDispatchFn = Callable[[ListenerRegistration, Any], Awaitable[Any] | Any]
type InterceptorFn = Callable[[Any], bool]

__all__ = [
    "Dispatcher",
    "InterceptorFn",
    "Listener",
    "ListenerRegistration",
    "QueueDispatchFn",
    "dispatch",
    "has_listeners",
    "muted",
    "queued_listener_name",
]


@dataclass(frozen=True, slots=True)
class ListenerRegistration:
    """Immutable record of a registered event listener."""

    event_type: type[Any]
    handler: Listener
    after_commit: bool = False
    queued: bool = False
    queue: str | None = None
    name: str = ""
    connection: str | None = None
    tries: int | None = None
    backoff: float | tuple[float, ...] | None = None
    timeout: float | None = None


def queued_listener_name(reg: ListenerRegistration) -> str:
    """Return the canonical unique identifier for a queued listener registration."""
    if reg.name:
        return str(reg.name)
    ev_name = f"{reg.event_type.__module__}.{reg.event_type.__qualname__}"
    h_mod = getattr(reg.handler, "__module__", "")
    h_qual = (
        getattr(reg.handler, "__qualname__", None)
        or getattr(reg.handler, "__name__", None)
        or type(reg.handler).__qualname__
    )
    return f"{ev_name}:{h_mod}.{h_qual}"


def _type_hierarchy(event_type: type[Any]) -> frozenset[type[Any]]:
    return frozenset(cls for cls in event_type.__mro__ if cls is not object)


async def _invoke_handler(handler: Listener, event: Any) -> None:
    result = handler(event)
    if inspect.isawaitable(result):
        await result


async def _await_if(result: Any) -> None:
    if inspect.isawaitable(result):
        await result


class Dispatcher:
    """Per-app event dispatcher backed by an instance-scoped ContextVar mute stack.

    Listeners registered with ``after_commit=False`` run at dispatch time.
    Listeners registered with ``after_commit=True`` (or ``listen_after_commit`` /
    ``listen_queued``) defer until the outermost active transaction commits when
    dispatched inside a transaction, and run immediately otherwise.
    """

    def __init__(self) -> None:
        self._registrations: list[ListenerRegistration] = []
        self._muted: contextvars.ContextVar[tuple[frozenset[type[Any]] | None, ...]] = (
            contextvars.ContextVar(f"karu_event_muted_{id(self)}", default=())
        )
        self.queue_dispatch: QueueDispatchFn | None = None
        self.interceptor: InterceptorFn | None = None
        self.broadcast_hook: Callable[[Any], Awaitable[None]] | None = None

    def set_queue_dispatch(self, fn: QueueDispatchFn | None) -> None:
        """Configure the JSON-safe enqueue callback used for queued listeners."""
        self.queue_dispatch = fn

    def set_interceptor(self, fn: InterceptorFn | None) -> None:
        """Install or clear an instance-scoped dispatch interceptor (e.g. EventFake)."""
        self.interceptor = fn

    def listen(
        self,
        event_type: type[Any],
        handler: Listener,
        *,
        after_commit: bool = False,
        queued: bool = False,
        queue: str | None = None,
        name: str = "",
        connection: str | None = None,
        tries: int | None = None,
        backoff: float | tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> None:
        """Register a listener for event_type and its subclasses."""
        reg = ListenerRegistration(
            event_type, handler, after_commit, queued, queue, name, connection,
            tries=tries, backoff=backoff, timeout=timeout,
        )  # fmt: skip
        self._registrations.append(reg)

    def add(self, registration: ListenerRegistration) -> None:
        """Register a prebuilt ListenerRegistration unchanged (all options preserved)."""
        self._registrations.append(registration)

    def listen_after_commit(self, event_type: type[Any], handler: Listener) -> None:
        """Register a listener that defers until the active transaction commits."""
        self.listen(event_type, handler, after_commit=True)

    def listen_at_dispatch(self, event_type: type[Any], handler: Listener) -> None:
        """Register a listener that always runs immediately at dispatch time."""
        self.listen(event_type, handler, after_commit=False)

    def listen_queued(
        self,
        event_type: type[Any],
        handler: Listener,
        *,
        queue: str | None = None,
        name: str = "",
        after_commit: bool = True,
        connection: str | None = None,
        tries: int | None = None,
        backoff: float | tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> None:
        """Register a listener dispatched through ``queue_dispatch`` when configured."""
        self.listen(
            event_type, handler, after_commit=after_commit, queued=True, queue=queue,
            name=name, connection=connection, tries=tries, backoff=backoff, timeout=timeout,
        )  # fmt: skip

    def registrations(self) -> tuple[ListenerRegistration, ...]:
        """Return an immutable snapshot of all registered listeners."""
        return tuple(self._registrations)

    def has_listeners(self, event_type: type[Any]) -> bool:
        """Return True if any listener matches event_type or its superclasses."""
        hierarchy = _type_hierarchy(event_type)
        return any(reg.event_type in hierarchy for reg in self._registrations)

    def is_muted(self, event_type: type[Any]) -> bool:
        """Return True if event_type (or all events) is muted in the current context."""
        stack = self._muted.get()
        if not stack:
            return False
        hierarchy = _type_hierarchy(event_type)
        for spec in stack:
            if spec is None:
                return True
            if any(muted_type in hierarchy for muted_type in spec):
                return True
        return False

    async def dispatch(self, event: Any) -> None:
        """Dispatch event to matching listeners in registration order."""
        event_type = type(event)
        if self.is_muted(event_type):
            return
        if self.interceptor is not None and self.interceptor(event) is False:
            return
        hierarchy = _type_hierarchy(event_type)
        matches = tuple(reg for reg in self._registrations if reg.event_type in hierarchy)
        in_tx = current_tx() is not None
        q_dispatch = self.queue_dispatch
        for reg in matches:
            if reg.queued and q_dispatch is not None:
                await self._dispatch_queued(q_dispatch, reg, event, in_tx=in_tx)
            elif reg.after_commit and in_tx:

                def _run(_h: Listener = reg.handler, _e: Any = event) -> Awaitable[Any] | Any:
                    return _h(_e)

                await _await_if(schedule_after_commit(_run))
            else:
                await _invoke_handler(reg.handler, event)
        if self.broadcast_hook is not None and callable(getattr(event, "broadcast_on", None)):
            await self.broadcast_hook(event)

    async def _dispatch_queued(
        self,
        q_dispatch: QueueDispatchFn,
        reg: ListenerRegistration,
        event: Any,
        *,
        in_tx: bool,
    ) -> None:
        if reg.after_commit and in_tx:

            def _enqueue(
                _q: QueueDispatchFn = q_dispatch,
                _r: ListenerRegistration = reg,
                _e: Any = event,
            ) -> Awaitable[Any] | Any:
                return _q(_r, _e)

            await _await_if(schedule_after_commit(_enqueue))
            return
        result = q_dispatch(reg, event)
        if inspect.isawaitable(result):
            await result

    @contextlib.contextmanager
    def muted(self, *event_types: type[Any]) -> Generator[None]:
        """Mute matching event types (or all events when omitted) in this context."""
        spec: frozenset[type[Any]] | None = None if not event_types else frozenset(event_types)
        token = self._muted.set((*self._muted.get(), spec))
        try:
            yield
        finally:
            self._muted.reset(token)


async def dispatch(event: Any) -> None:
    """Dispatch an event on the active application's event dispatcher."""
    dispatcher: Dispatcher = require_app("karu.event.dispatch").events
    await dispatcher.dispatch(event)


def has_listeners(event_type: type[Any]) -> bool:
    """Return True if the active application has listeners for event_type."""
    dispatcher: Dispatcher = require_app("karu.event.has_listeners").events
    return dispatcher.has_listeners(event_type)


@contextlib.contextmanager
def muted(*event_types: type[Any]) -> Generator[None]:
    """Mute event types (or all events) on the active application's dispatcher."""
    dispatcher: Dispatcher = require_app("karu.event.muted").events
    with dispatcher.muted(*event_types):
        yield
