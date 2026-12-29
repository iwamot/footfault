"""The outside calls a run makes, as Python reports them to audit hooks."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from itertools import accumulate
from types import CodeType, FrameType

from footfault._held import own
from footfault._ours import OURS

# The events told of, and which of their arguments says what was called for.
_EVENTS = {
    "open": 0,
    "os.chmod": 0,
    "os.link": 0,
    "os.mkdir": 0,
    "os.posix_spawn": 0,
    "os.remove": 0,
    "os.rename": 0,
    "os.rmdir": 0,
    "os.symlink": 0,
    "os.system": 0,
    "os.truncate": 0,
    "socket.connect": 1,
    "socket.getaddrinfo": 0,
    "socket.sendto": 1,
    "sqlite3.connect": 0,
    "subprocess.Popen": 1,
}
# What Python reports two functions by the name of one as.
_ALSO = {
    "os.remove": "os.unlink",
    "os.rename": "os.replace",
    "socket.connect": "socket.connect_ex",
}


@dataclass(frozen=True)
class Step:
    """A line that led to an outside call, and the function it is in."""

    file: str
    line: int
    code: CodeType
    module: str

    @property
    def named(self) -> str:
        """The function, as a patch of it is named."""
        name = self.code.co_qualname.removesuffix(".__init__")
        if "." in name:
            return name
        # A package often gives what a module inside it defines, and the name it
        # gives that by is the one code uses.
        held = own(sys.modules.get(self.module)).get(name)
        packages = accumulate(self.module.split("."), "{}.{}".format)
        gives = (
            package
            for package in packages
            if held is not None and own(sys.modules.get(package)).get(name) is held
        )
        return f"{next(gives, self.module)}.{name}"


@dataclass(frozen=True)
class Made:
    """An outside call: the event it was reported as, and what it was for."""

    event: str
    given: object
    only_reads: bool = False


@dataclass
class Outside:
    """The outside calls of one run, those made alike kept once: by the lines
    that led to each, the nearest first."""

    # The code that runs the target: what called that is not of the run.
    run: frozenset[CodeType]
    calls: dict[tuple[Step, ...], Made] = field(default_factory=dict)
    # Those made from a thread, which nothing says is the run's own.
    apart: set[tuple[Step, ...]] = field(default_factory=set)


# The run being watched. A hook cannot be taken off, so the one there is does
# nothing while this is empty.
_WATCHED: list[Outside] = []
_HOOKED: list[bool] = []


def watch(outside: Outside) -> None:
    """Keep the outside calls made from now on, until `unwatch`."""
    if not _HOOKED:
        _HOOKED.append(True)
        sys.addaudithook(_keep)
    _WATCHED[:] = [outside]


def unwatch() -> None:
    """Keep no more calls."""
    _WATCHED.clear()


def _keep(event: str, args: tuple[object, ...]) -> None:
    # What this calls may be what the run has replaced, so it only notes what
    # there is; sense is made of it after the run. A copy, as a thread can go on
    # past the run.
    if event in _EVENTS and _WATCHED:
        with OURS:
            for outside in _WATCHED[:]:
                _add(outside, made(event, args), sys._getframe(1))


def made(event: str, args: tuple[object, ...]) -> Made:
    """The call an audit event tells of."""
    given = args[_EVENTS[event]]
    if event != "open":
        return Made(event, given)
    _, mode, flags = args
    if isinstance(mode, str):
        return Made("open", given, not set(mode) & set("wax+"))
    # Only `os.open` has no mode.
    writes = isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR)
    return Made("os.open", given, not writes)


def _add(outside: Outside, call: Made, frame: FrameType | None) -> None:
    steps: list[Step] = []
    while frame is not None and frame.f_code not in outside.run:
        code = frame.f_code
        module = frame.f_globals.get("__name__")
        steps.append(Step(code.co_filename, frame.f_lineno, code, str(module)))
        frame = frame.f_back
    key = tuple(steps)
    outside.calls.setdefault(key, call)
    if frame is None:
        outside.apart.add(key)


def called(steps: tuple[Step, ...], at: int, event: str) -> str:
    """The name of what the step at `at` called: the function it went on to, or,
    where that is not written in Python, the one the event is of."""
    inner = [step for step in steps[:at] if step.module != "contextlib"]
    if inner:
        return inner[-1].named
    other = _ALSO.get(event, event)
    names = steps[at].code.co_names
    if event.rpartition(".")[2] in names or other.rpartition(".")[2] not in names:
        return event
    return other
