"""Whether it is footfault that is at work, whose own calls are never replaced."""

from __future__ import annotations

import threading
from collections.abc import Callable
from functools import wraps


class _Working(threading.local):
    """What a thread does now: `yes` while it is footfault's own work."""

    yes = False


WORKING = _Working()


class _As:
    """Makes `WORKING` say so within a `with`, and what it said before after it."""

    def __init__(self, *, yes: bool) -> None:
        self._yes = yes

    def __enter__(self) -> None:
        _BEFORE.said.append(WORKING.yes)
        WORKING.yes = self._yes

    def __exit__(self, *_: object) -> None:
        WORKING.yes = _BEFORE.said.pop()


class _Before(threading.local):
    def __init__(self) -> None:
        self.said: list[bool] = []


_BEFORE = _Before()
OURS = _As(yes=True)
THEIRS = _As(yes=False)


def ours[**P, T](work: Callable[P, T]) -> Callable[P, T]:
    """Have what `work` calls be the real calls."""

    @wraps(work)
    def working(*args: P.args, **kwargs: P.kwargs) -> T:
        __tracebackhide__ = True
        with OURS:
            return work(*args, **kwargs)

    return working
