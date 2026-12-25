"""Shared base for fakes: a fake takes effect inside ``with``, and says so when it never did."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, ClassVar, Self

__all__ = ["Fake", "InstalledFake", "swap_interceptor", "track"]


def swap_interceptor(target: Any, hook: Any) -> Any:
    """Set ``target``'s interceptor and return the one it had."""
    previous = target.interceptor
    target.set_interceptor(hook)
    return previous


def _after_entering(method: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse to read a fake that was never entered: it recorded nothing, whatever happened."""

    @functools.wraps(method)
    def checked(self: Fake, *args: Any, **kwargs: Any) -> Any:
        if not self.entered:
            raise RuntimeError(
                f"{self.never_entered()} ({getattr(method, '__name__', 'it')} has nothing to read.)"
            )
        return method(self, *args, **kwargs)

    return checked


class Fake:
    """A test double that changes nothing until ``with`` (or ``async with``) enters it.

    Methods named ``assert_*``, and the methods and properties in ``reads``, raise a
    ``RuntimeError`` on a fake that was never entered.
    """

    reads: ClassVar[tuple[str, ...]] = ()
    entered = False
    helper = ""  # the TestClient method that made it, for the error message

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name, attr in list(vars(cls).items()):
            if not (name.startswith("assert_") or name in cls.reads):
                continue
            if isinstance(attr, property) and attr.fget is not None:
                setattr(cls, name, property(_after_entering(attr.fget), doc=attr.__doc__))
            else:
                setattr(cls, name, _after_entering(attr))

    def never_entered(self) -> str:
        call = f"client.{self.helper}(...)" if self.helper else f"{type(self).__name__}(...)"
        return (
            f"{call} was never entered, so it replaced nothing and the real service ran. "
            f"Write `with {call} as fake:`."
        )

    def _install(self) -> None:
        raise NotImplementedError

    def _uninstall(self) -> None:
        raise NotImplementedError

    def __enter__(self) -> Self:
        self._install()
        self.entered = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._uninstall()

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)


class InstalledFake(Fake):
    """Install ``hook`` on enter and put back whatever was there on exit.

    ``swap(hook)`` installs a hook and returns the previous one. Previous hooks are kept on a
    stack, so entering the same fake twice still restores the original.
    """

    def __init__(self, swap: Callable[[Any], Any], hook: Any) -> None:
        self._swap = swap
        self._hook = hook
        self._replaced: list[Any] = []

    def _install(self) -> None:
        self._replaced.append(self._swap(self._hook))

    def _uninstall(self) -> None:
        if self._replaced:
            self._swap(self._replaced.pop())


def track[F](owner: Any, fake: F, helper: str) -> F:
    """Let a ``TestClient`` owner fail its next action if ``fake`` is never entered."""
    pending = getattr(owner, "_pending_fakes", None)
    if pending is not None:
        setattr(fake, "helper", helper)  # noqa: B010 - F is any object with ``entered``
        pending.append(fake)
    return fake
