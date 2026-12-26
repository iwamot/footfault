"""Promises checked on every run, each told apart by its name."""

from __future__ import annotations

import inspect
import logging
import sys
import traceback
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from footfault._cases import _RESULT, Case, _brief, _here, _story, count_promise

_R = TypeVar("_R")


class _LeftOut(Exception):
    """A promise says nothing about the run it was called with."""


def only_when(holds: object) -> None:
    """
    Leave a run out of the promise that calls this, unless `holds`.

    For a promise given to `check` that is about some of the runs only, such
    as those in which every search failed. The run is not counted as one the
    promise was checked on, and a promise left with no run is reported.

    Args:
        holds (object): Whether the promise says something about the run.
    """
    __tracebackhide__ = True
    if not holds:
        raise _LeftOut(
            "`only_when` is for a promise given to `check`. In a loop over the"
            " cases, leave a run out with `if`."
        )


# How many lines of a run's log the report shows; the last ones, which are
# the nearest to what the promise saw.
_LOG_LINES = 20


class _Logged(logging.Handler):
    """Keeps what is logged while a run is made."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def lines(self) -> list[str]:
        """What the run logged, a line each, with what was raised if logged."""
        lines: list[str] = []
        for record in self.records:
            said = record.getMessage().splitlines() or [""]
            lines.append(f"{record.levelname} {record.name}: {said[0]}")
            lines += said[1:]
            raised = record.exc_info[1] if record.exc_info else None
            if raised is not None:
                lines += traceback.format_exception_only(raised)[-1].splitlines()
        return lines


def _next_run(runs: Iterator[Case[_R]]) -> tuple[Case[_R] | None, list[str]]:
    """Make the next run, and give it with what was logged meanwhile."""
    logged = _Logged()
    root = logging.getLogger()
    root.addHandler(logged)
    try:
        case = next(runs, None)
    finally:
        root.removeHandler(logged)
    return case, logged.lines()


@dataclass
class _Checked:
    """What became of one promise over the runs."""

    promise: Callable[..., object]
    runs: int = 0
    broken: int = 0
    # What the first run that broke it tells, a line each.
    first: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        named = getattr(self.promise, "__name__", "")
        if not named or named == "<lambda>":
            return _brief(self.promise)
        return named.replace("_", " ").strip()


def check(runs: Iterable[Case[_R]], *promises: Callable[[Case[_R]], None]) -> int:
    """
    Check every promise on every run, and tell which were broken, by name.

    A promise is a function that takes a case and asserts what the code must
    keep whatever fails, named after that: `no_request_is_answered_twice`.
    Each is called right after each run, in the order given, so it can look
    at what the run left behind. One that is broken does not keep the others
    from being checked, nor the later runs from being made.

    A promise that calls `only_when` is checked on the runs it holds for. One
    left with no run at all passed without looking at anything, and is
    reported like a broken one.

    Args:
        runs (Iterable[Case]): The cases, as `cases` gives them. To check the
            run with nothing failing in some other way, take it first with
            `next`.
        *promises (Callable[[Case], None]): The promises.

    Returns:
        int: How many runs there were, whichever of them each promise was
            checked on, to compare with how many the test is to make.

    Raises:
        AssertionError: A promise was broken, or was checked on no run. It
            names each promise and, for a broken one, tells what happened in
            the first run that broke it, with what that run logged. A promise is broken by an `assert`
            that fails, by `pytest.fail`, and by a `pytest.raises` in which
            nothing was raised.
        TypeError: No promise is given, one is not a function, or one
            returned something, as when it gives a condition in place of
            asserting it.
        BaseException: What a promise raises other than to say that it is
            broken, and what `cases` raises. It carries a note of the promises
            broken in the runs before it.
    """
    __tracebackhide__ = True
    if not promises:
        raise TypeError(
            "`check` takes the cases and then the promises to check on them, as"
            " `check(cases(target, boundaries), nothing_is_left_open)` does."
        )
    for promise in promises:
        if not callable(promise):
            raise TypeError(
                f"A promise is a function that takes a case, and not {promise!r}."
            )
    checked = [_Checked(promise) for promise in promises]
    made = 0
    try:
        each_run = iter(runs)
        while True:
            case, logged = _next_run(each_run)
            if case is None:
                break
            made += 1
            for each in checked:
                try:
                    said = each.promise(case)
                except _LeftOut:
                    continue
                except _breaking() as error:
                    each.broken += 1
                    if not each.first:
                        each.first = _told(case, error, logged)
                else:
                    if said is not None:
                        if inspect.iscoroutine(said):
                            said.close()
                        raise TypeError(
                            f"The promise `{each.name}` returned {_brief(said)}. A"
                            " promise asserts what must hold, and returns nothing."
                        )
                each.runs += 1
    except BaseException as error:
        # What ends the runs early is often what a broken promise leads to in
        # a later run, so the promise is the thing to tell.
        broken = [each for each in checked if each.broken]
        if broken:
            names = ", ".join(each.name for each in broken)
            error.add_note(f"footfault: broken before this: {names}")
            for each in broken:
                for line in _broken(each):
                    error.add_note(f"footfault: {line}")
        raise
    if any(each.broken or not each.runs for each in checked):
        raise AssertionError(_report(checked))
    for each in checked:
        count_promise(each.name, each.runs)
    return made


def _breaking() -> tuple[type[BaseException], ...]:
    """What a promise raises to say that it is broken."""
    if "pytest" not in sys.modules:
        return (AssertionError,)
    import pytest

    # `pytest.fail`, and a `pytest.raises` in which nothing was raised.
    return (AssertionError, pytest.fail.Exception)


def _told(case: Case[_R], error: BaseException, logged: list[str]) -> list[str]:
    """What happened in a run that broke a promise, and where it broke."""
    here = _here()
    lines = [
        str(case),
        *_story(case, here),
        f"the target returned {_brief(case.result, _RESULT)}",
    ]
    if logged:
        left_out = len(logged) - _LOG_LINES
        lines.append("the run logged:")
        if left_out > 0:
            lines.append(f"    ({left_out} lines before these)")
        lines += [f"    {line}" for line in logged[-_LOG_LINES:]]
    # Past the frame of `check` itself, and without the frames that ask to be
    # left out, as those of `pytest.fail` do. A promise that is no Python
    # function leaves none.
    raised = error.__traceback__
    made = traceback.StackSummary.extract(
        (frame, line)
        for frame, line in traceback.walk_tb(raised and raised.tb_next)
        if not frame.f_locals.get("__tracebackhide__")
    )
    if made:
        frame = made[-1]
        path = Path(frame.filename)
        if here is not None and path.is_relative_to(here):
            path = path.relative_to(here)
        source = f": {frame.line}" if frame.line else ""
        lines.append(f"broken at {path.as_posix()}:{frame.lineno}{source}")
    return [*lines, *_without(str(case), str(error).splitlines())]


# How long pytest lets what it shows of a value be, before it cuts the middle
# out.
_SHOWN = 240


def _without(run: str, said: list[str]) -> list[str]:
    """What an assertion said, with `case` where pytest showed the case.

    pytest explains a failed `assert case.result ...` with what `case` is, as
    `+  where 'failed' = <the case>.result`. That is the run, which the report
    has told already, at the length of a line.
    """
    shown = [run]
    if len(run) > _SHOWN:
        head = (_SHOWN - 3) // 2
        shown.append(f"{run[:head]}...{run[len(run) - (_SHOWN - 3 - head) :]}")
    lines = []
    for line in said:
        if line.lstrip().startswith("+"):
            for each in shown:
                line = line.replace(f"= {each}", "= case")
        lines.append(line)
    return lines


def _report(checked: list[_Checked]) -> str:
    broken = [each.name for each in checked if each.broken]
    unchecked = [each.name for each in checked if not each.runs]
    counts = [
        f"{len(names)} {what}"
        for names, what in ((broken, "broken"), (unchecked, "not checked"))
        if names
    ]
    names = ", ".join([*broken, *unchecked])
    lines = [f"{' and '.join(counts)}, of {len(checked)} promises: {names}"]
    for each in checked:
        if not each.runs:
            lines.append(f"not checked: {each.name}, which no run was left for")
        elif not each.broken:
            lines.append(f"kept: {each.name}, in {_runs(each)}")
        else:
            lines += _broken(each)
    return "\n".join(lines)


def _runs(each: _Checked) -> str:
    return "1 run" if each.runs == 1 else f"{each.runs} runs"


def _broken(each: _Checked) -> list[str]:
    """A broken promise, with what the first run that broke it tells."""
    return [
        f"broken: {each.name}, in {each.broken} of {_runs(each)}, the first:",
        *(f"    {line}" for line in each.first),
    ]
