"""Which paths through the code a run takes, told by the lines, the branches and
the exceptions it goes through."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from types import CodeType

# The folders that installers put libraries in, in any environment.
_LIBRARIES = tuple(
    f"{os.sep}{name}{os.sep}" for name in ("site-packages", "dist-packages")
)


def in_library(file: str) -> bool:
    """Whether a file is where an installer puts those of a library."""
    # Without `any`, which a run may have replaced.
    for folder in _LIBRARIES:
        if folder in file:
            return True
    return False


# A place in a file, and what happened there.
Path = tuple[str, int, str, int]

_MONITORING = sys.monitoring
_EVENTS = _MONITORING.events
# Those kept for no kind of tool come first: a debugger is 0, coverage 1, a
# profiler 2 and an optimizer 5.
_IDS = (4, 3, 5, 2, 1, 0)


def taken_tool() -> int:
    """Take a place of `sys.monitoring`, to be given back with `free_tool_id`."""
    free = next((each for each in _IDS if _MONITORING.get_tool(each) is None), None)
    if free is None:
        raise RuntimeError(
            "footfault follows the code with `sys.monitoring`, and other tools have"
            " taken every place it has."
        )
    _MONITORING.use_tool_id(free, "footfault")
    return free


class Paths:
    """Keeps the paths taken in the files that are not known to be others'."""

    def __init__(self, others: tuple[str, ...]) -> None:
        self.taken: set[Path] = set()
        self._others = others
        self._id: int | None = None

    def watch(self) -> None:
        """Keep the paths taken from now on, in any thread, until `unwatch`."""
        self._id = free = taken_tool()
        for event, callback in self._callbacks().items():
            _MONITORING.register_callback(free, event, callback)
        _MONITORING.set_events(free, sum(self._callbacks()))

    def unwatch(self) -> None:
        """Keep no more paths."""
        if self._id is None:
            return
        _MONITORING.set_events(self._id, _EVENTS.NO_EVENTS)
        for event in self._callbacks():
            _MONITORING.register_callback(self._id, event, None)
        _MONITORING.free_tool_id(self._id)
        self._id = None

    def _callbacks(self) -> dict[int, Callable[..., object]]:
        return {
            _EVENTS.LINE: self._line,
            _EVENTS.BRANCH: self._branch,
            # One that goes no further, as in `contextlib.suppress`, or that
            # leaves a function, may lead to no line or branch of its own.
            _EVENTS.EXCEPTION_HANDLED: self._handled,
            _EVENTS.PY_UNWIND: self._left,
        }

    # What these call may be what the run has replaced, so they only note what
    # there is; whose the files are is settled after the run.

    def _skips(self, file: str) -> bool:
        return file.startswith(self._others) or in_library(file)

    def _line(self, code: CodeType, line: int) -> object:
        if self._skips(code.co_filename):
            return _MONITORING.DISABLE
        self.taken.add((code.co_filename, line, "line", 0))
        return None

    def _branch(self, code: CodeType, at: int, to: int) -> object:
        if self._skips(code.co_filename):
            return _MONITORING.DISABLE
        # Told apart by where it goes, within the code at this line.
        self.taken.add((code.co_filename, code.co_firstlineno, f"branch {at}", to))
        return None

    def _handled(self, code: CodeType, at: int, _: BaseException) -> None:
        if not self._skips(code.co_filename):
            self.taken.add((code.co_filename, code.co_firstlineno, "handled", at))

    def _left(self, code: CodeType, at: int, _: BaseException) -> None:
        if not self._skips(code.co_filename):
            self.taken.add((code.co_filename, code.co_firstlineno, "left", at))
