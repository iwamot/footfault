"""What a run is told as, in lines of text, from what was found out about it."""

from __future__ import annotations

import re
import reprlib
from collections.abc import Collection, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from footfault._outside import called

if TYPE_CHECKING:
    from footfault._outside import Made, Step
    from footfault._plans_logic import _Line
    from footfault._runs import Patch, Result

# Whose a file is; footfault's own counts as Python's.
_Whose = Literal["code", "library", "python"]


class _Brief(reprlib.Repr):
    """Short reprs that are the same in every run of a test."""

    def __init__(self, most: int) -> None:
        super().__init__()
        self.maxlevel = 3
        self.maxlist = self.maxtuple = self.maxdict = self.maxset = 6
        self.maxstring = self.maxlong = self.most = most
        # Cut further below, once the address in it, if any, is gone.
        self.maxother = 5 * most

    def repr_instance(self, x: object, level: int) -> str:
        kind = type(x)
        if kind.__repr__ is object.__repr__:
            return f"<{kind.__name__}>"
        if isinstance(x, bytes | bytearray):
            # Its whole repr can be large.
            x = x[: self.maxother]
        said = re.sub(r" at 0x[0-9a-fA-F]+", "", super().repr_instance(x, level))
        # Both ends tell more than the start alone, as of a path.
        half = self.most // 2
        return (
            said
            if len(said) <= self.most
            else f"{said[: half - 2]}...{said[1 - half :]}"
        )


_ARGUMENT = _Brief(40)
_RESULT = _Brief(120)


def _brief(value: object, by: _Brief = _ARGUMENT) -> str:
    said = by.repr(value)
    most = 2 * by.most
    return said if len(said) <= most else said[: most - 3] + "..."


def _fitting(said: Sequence[str]) -> str:
    """As many of the arguments of a call as fit on a line with the rest."""
    shown: list[str] = []
    room = 80
    for each in said:
        room -= len(each) + 2
        if shown and room < 0:
            return ", ".join([*shown, "..."])
        shown.append(each)
    return ", ".join(shown)


def _from(file: str, here: Path | None) -> Path:
    """A file as it is named from `here`."""
    path = Path(file)
    if here is not None and path.is_relative_to(here):
        return path.relative_to(here)
    return path


def _places(
    lines: Sequence[_Line],
    whose: Mapping[str, _Whose],
    here: Path | None,
    most: int = 3,
) -> list[str]:
    """Where a call was made: the nearest lines of the code under test or its
    tests, or, where only a library's led to the call, as in a task it started,
    the nearest of those. `whose` tells of each file whose it is."""
    for wanted in ("code", "library"):
        found = [
            f"{_from(file, here)}:{line} in {function}"
            for file, line, function in lines
            if whose[file] == wanted
        ]
        if found:
            return found[:most]
    return []


def _story[R](result: Result[R], places: Mapping[int, Sequence[str]]) -> Iterator[str]:
    """Where the calls a run failed were made, and the calls it went on to. `places`
    are those of each call it failed, by its position, the nearest first."""
    failed = [start.at for start in result._starts if start.at < len(result._calls)]
    for at, until in pairwise([*failed, len(result._calls)]):
        # A line each, the nearest first: together they outrun a terminal.
        for nth, place in enumerate(places.get(at, [])):
            yield f"    from {place}" if nth else f"call #{at} was made at {place}"
        later = [
            f"{call} (failed)" if call.failure is not None else str(call)
            for call in result._calls[at + 1 : until]
        ]
        if len(later) > 6:
            # How it began and how it ended tell the most.
            later[3:-2] = [f"{len(later) - 5} more"]
        if later or until == len(result._calls):
            yield f"after that: {', '.join(later) or 'no more calls'}"


def _listed[R](
    result: Result[R], places: Sequence[str | None], beyond: Sequence[str]
) -> Iterator[str]:
    """Every call of a run, each made at one of `places`, the patched functions it did
    not call, and what it called that is not among them."""
    for at, (call, place) in enumerate(zip(result._calls, places, strict=True)):
        yield (
            f"call #{at} to {call}"
            + ("" if place is None else f" at {place}")
            + ("" if call._ways else " (has no failure)")
        )
    called = {call._patch for call in result._calls}
    missed = [str(each) for each in result._patches if each not in called]
    if missed:
        yield f"not called: {', '.join(missed)}"
    for each in beyond:
        yield f"not patched: {each}"


def ending[R](result: Result[R]) -> str:
    """How the target ended, in a line."""
    if result._raised is not None:
        return f"the target raised {_brief(result._raised, _RESULT)}"
    return f"the target returned {_brief(result.return_value, _RESULT)}"


def _is_made_for_python(steps: Sequence[Step]) -> bool:
    """Whether an outside call was made by a patch's call, to import a module, to show
    the lines of a traceback, or to measure coverage."""
    return any(
        step.module in ("footfault._runs", "linecache", "traceback")
        or step.module.startswith("coverage.")
        or step.file.startswith("<frozen importlib")
        for step in steps
    )


# Where the system keeps what programs read, such as time zones and certificates.
_SYSTEM = ("/etc/", "/proc/", "/sys/", "/usr/")


def _comes_along(only_reads: bool, path: str, whose: _Whose) -> bool:
    """Whether a call uses a device, or reads a file of the system, of Python or
    of a library. `path` is where the file really is, and `whose` tells whose."""
    return path.startswith("/dev/") or (
        only_reads and (path.startswith(_SYSTEM) or whose != "code")
    )


def _named_beyond(
    calls: Mapping[tuple[Step, ...], Made],
    apart: AbstractSet[tuple[Step, ...]],
    whose: Mapping[str, _Whose],
    here: Path | None,
    *,
    given: bool,
) -> list[str]:
    """Outside calls by the nearest line of the code under test, or of a library where
    none of its lines led to it, those told alike once. Those `apart` may not be the
    run's, so they are told of only where the code led to them. With `given`, what the
    first was for is told as well."""
    found: dict[str, str] = {}
    for steps, call in calls.items():
        led = [whose[step.file] for step in steps]
        kinds = ("code",) if steps in apart else ("code", "library")
        at = next((led.index(each) for each in kinds if each in led), None)
        # A file opened by its number was opened by its name before.
        if at is None or isinstance(call.given, int):
            continue
        step = steps[at]
        name = called(steps, at, call.event)
        place = f"{_from(step.file, here)}:{step.line} in {step.code.co_name}"
        found.setdefault(
            f"{name} at {place}",
            f"{name}({_brief(call.given)}) at {place}"
            if given
            else f"{name} at {place}",
        )
    return list(found.values())


def _no_when_held(result: Result[object], patches: Sequence[Patch]) -> bool:
    """Whether the run called what can fail, and no `when` of a failure ever held."""
    return any(
        call._patch in patches and call._patch.failures for call in result._calls
    ) and not any(call._ways for call in result._calls)


def _missed(result: Result[object], patches: Sequence[Patch]) -> Sequence[Patch] | None:
    """The patches to tell of where the run called none that it is about, or None
    where it called one. Those that only answer are left out when some list
    failures."""
    looked_for = [patch for patch in patches if patch.failures] or patches
    if any(call._patch in looked_for for call in result._calls):
        return None
    return looked_for if result._calls else patches


def _none_called(missed: Sequence[Patch], why: str, beyond: Sequence[str]) -> str:
    """What to say where the run called none of `missed`, with why that may be, and
    what it called instead."""
    instead = " It called these:" if beyond else ""
    instead += "".join(f"\n  {each}" for each in beyond)
    if not missed:
        return f"No patch is given, so there is no call to fail.{instead}"
    names = ", ".join(str(patch) for patch in missed)
    return f"The run with no call failing called none of {names}.{why}{instead}"


def _tried(runs: int, failed: Mapping[str, int], beyond: Collection[str]) -> str:
    """How many runs there were, how many of them failed each call, and what they
    called that is no patch."""
    said = ", ".join(f"{name} x{times}" for name, times in failed.items())
    some = [*beyond][:3]
    if len(beyond) > 3:
        some.append(f"{len(beyond) - 3} more")
    return f"{_number_of(runs)}, failing {said or 'nothing'}" + (
        f"; not patched: {', '.join(some)}" if some else ""
    )


def _number_of(runs: int) -> str:
    return "1 run" if runs == 1 else f"{runs} runs"


# How many lines of a run's log the report shows; the last ones, which are
# the nearest to what the assertion saw.
_LOG_LINES = 20


def _logged(lines: Sequence[str]) -> list[str]:
    """What a run logged, for the report."""
    if not lines:
        return []
    left_out = len(lines) - _LOG_LINES
    return [
        "the run logged:",
        *([f"    ({left_out} lines before these)"] if left_out > 0 else []),
        *(f"    {line}" for line in lines[-_LOG_LINES:]),
    ]


def _broken_at(
    file: str, line: int | None, source: str | None, here: Path | None
) -> str:
    """The line an assertion broke at."""
    said = f"broken at {_from(file, here).as_posix()}:{line}"
    return f"{said}: {source}" if source else said
