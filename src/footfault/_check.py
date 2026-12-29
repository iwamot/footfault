"""Assertions checked on every run, each told apart by its name."""

from __future__ import annotations

import inspect
import logging
import sys
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from footfault._asserts import Asserts
from footfault._runs import (
    _RESULT,
    Result,
    _brief,
    _here,
    _story,
    count_assertion,
    ending,
)

# How many lines of a run's log the report shows; the last ones, which are
# the nearest to what the assertion saw.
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
            said = _message(record).splitlines() or [""]
            lines.append(f"{record.levelname} {record.name}: {said[0]}")
            lines += said[1:]
            raised = record.exc_info[1] if record.exc_info else None
            if raised is not None:
                lines += traceback.format_exception_only(raised)[-1].splitlines()
        return lines


def _message(record: logging.LogRecord) -> str:
    # One that cannot be put together, as with too few arguments, does not stop the
    # code that logs it, so it does not stop the runs either.
    with suppress(Exception):
        return record.getMessage()
    return f"{_brief(record.msg, _RESULT)} % {_brief(record.args)}"


def _next_run[R](results: Iterator[Result[R]]) -> tuple[Result[R] | None, list[str]]:
    """Make the next run, and give it with what was logged meanwhile."""
    logged = _Logged()
    root = logging.getLogger()
    root.addHandler(logged)
    try:
        result = next(results, None)
    finally:
        root.removeHandler(logged)
    return result, logged.lines()


@dataclass
class _Checked:
    """What became of one assertion over the runs."""

    assertion: Callable[..., object]
    runs: int = 0
    broken: int = 0
    # The lines of its `assert`s that no run got to, though some got to others.
    left: list[int] = field(default_factory=list)
    # What the first run that broke it tells, a line each.
    first: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        named = getattr(self.assertion, "__name__", "")
        if not named or named == "<lambda>":
            return _brief(self.assertion)
        return named.replace("_", " ").strip()


def check[R](
    results: Iterable[Result[R]], *assertions: Callable[[Result[R]], None]
) -> int:
    """
    Check every assertion on every run, and tell which were broken, by name.

    An assertion is a function that takes a result and asserts what must hold
    whatever fails, named after that: `no_request_is_answered_twice`.
    Each is called right after each run, in the order given, so it can look
    at what the run left behind. One that is broken does not stop the others
    from being checked, nor the later runs from being made.

    An assertion about some of the runs only leaves the others out with `if`. A
    run counts for it when it got to an `assert`, or to a function that
    asserts, such as `pytest.raises`. One that got there in no run passed
    without looking at anything, and is reported like a broken one. So is one
    with an `assert` of its own that no run got to, by the line of that.

    Args:
        results (Iterable[Result]): One for each run, as `run` gives them. To check the
            run with nothing failing in some other way, take it first with
            `next`.
        *assertions (Callable[[Result], None]): The assertions.

    Returns:
        int: How many runs there were, whichever of them each assertion was
            checked on, to compare with how many the test is to make.

    Raises:
        AssertionError: An assertion was broken, or was not checked. It
            names each assertion and, for a broken one, tells what happened in
            the first run that broke it, with what that run logged. An assertion is broken by an `assert`
            that fails, by `pytest.fail`, and by a `pytest.raises` in which
            nothing was raised.
        TypeError: No assertion is given, one is not a function, or one
            returned something, as when it gives a condition in place of
            asserting it.
        BaseException: What an assertion raises other than to say that it is
            broken, and what `run` raises. It carries a note of the assertions
            broken in the runs before it.
    """
    __tracebackhide__ = True
    if not assertions:
        raise TypeError(
            "`check` takes the results and then the assertions to check on them, as"
            " `check(run(target, patches), nothing_is_left_open)` does."
        )
    for assertion in assertions:
        if not callable(assertion):
            raise TypeError(
                f"An assertion is a function that takes a result, and not {assertion!r}."
            )
    checked = [_Checked(assertion) for assertion in assertions]
    asserts = Asserts()
    made = 0
    try:
        each_run = iter(results)
        while True:
            result, logged = _next_run(each_run)
            if result is None:
                break
            made += 1
            for each in checked:
                try:
                    with asserts.followed(each.assertion):
                        said = each.assertion(result)
                except _breaking() as error:
                    each.broken += 1
                    if not each.first:
                        each.first = _told(result, error, logged)
                else:
                    if said is not None:
                        if inspect.iscoroutine(said):
                            said.close()
                        raise TypeError(
                            f"The assertion `{each.name}` returned {_brief(said)}. It"
                            " asserts what must hold, and returns nothing."
                        )
                    if not asserts.reached:
                        continue
                each.runs += 1
    except BaseException as error:
        # What ends the runs early is often what a broken assertion leads to in
        # a later run, so the assertion is the thing to tell.
        broken = [each for each in checked if each.broken]
        if broken:
            names = ", ".join(each.name for each in broken)
            error.add_note(f"footfault: broken before this: {names}")
            for each in broken:
                for line in _broken(each):
                    error.add_note(f"footfault: {line}")
        raise
    for each in checked:
        if each.runs and not each.broken:
            each.left = asserts.left(each.assertion)
    if any(each.broken or each.left or not each.runs for each in checked):
        raise AssertionError(_report(checked, made))
    for each in checked:
        count_assertion(each.name, each.runs)
    return made


def _breaking() -> tuple[type[BaseException], ...]:
    """What an assertion raises to say that it is broken."""
    if "pytest" not in sys.modules:
        return (AssertionError,)
    import pytest

    # `pytest.fail`, and a `pytest.raises` in which nothing was raised.
    return (AssertionError, pytest.fail.Exception)


def _told[R](result: Result[R], error: BaseException, logged: list[str]) -> list[str]:
    """What happened in a run that broke an assertion, and where it broke."""
    here = _here()
    lines = [
        str(result),
        *_story(result, here),
        ending(result),
    ]
    if logged:
        left_out = len(logged) - _LOG_LINES
        lines.append("the run logged:")
        if left_out > 0:
            lines.append(f"    ({left_out} lines before these)")
        lines += [f"    {line}" for line in logged[-_LOG_LINES:]]
    # Past the frame of `check` itself, and without the frames that ask to be
    # left out, as those of `pytest.fail` do. An assertion that is no Python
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
    return [*lines, *_without(str(result), str(error).splitlines())]


# How long pytest lets what it shows of a value be, before it cuts the middle
# out.
_SHOWN = 240


def _without(result: str, said: list[str]) -> list[str]:
    """What an assertion said, with `result` where pytest showed the run.

    pytest explains a failed `assert result.return_value ...` with what `result` is, as
    `+  where 'failed' = <the result>.return_value`. That is the run, which the report
    has told already, at the length of a line.
    """
    shown = [result]
    if len(result) > _SHOWN:
        head = (_SHOWN - 3) // 2
        shown.append(f"{result[:head]}...{result[len(result) - (_SHOWN - 3 - head) :]}")
    lines = []
    for line in said:
        if line.lstrip().startswith("+"):
            for each in shown:
                line = line.replace(f"= {each}", "= result")
        lines.append(line)
    return lines


def _report(checked: list[_Checked], made: int) -> str:
    broken = [each.name for each in checked if each.broken]
    unchecked = [each.name for each in checked if each.left or not each.runs]
    counts = [
        f"{len(names)} {what}"
        for names, what in ((broken, "broken"), (unchecked, "not checked"))
        if names
    ]
    names = ", ".join([*broken, *unchecked])
    lines = [f"{' and '.join(counts)}, of {len(checked)} assertions: {names}"]
    for each in checked:
        if not each.runs:
            why = "no run got to an `assert` in it" if made else "there was no run"
            lines.append(f"not checked: {each.name}, as {why}")
        elif each.left:
            which = _either([str(line) for line in each.left])
            why = f"no run got to the `assert` at line {which}"
            lines.append(f"not checked: {each.name}, as {why}")
        elif not each.broken:
            lines.append(f"ok: {each.name}, in {_runs(each)}")
        else:
            lines += _broken(each)
    return "\n".join(lines)


def _either(names: list[str]) -> str:
    """The names as they are said: `a`, `a or b`, `a, b, or c`."""
    if len(names) < 3:
        return " or ".join(names)
    return f"{', '.join(names[:-1])}, or {names[-1]}"


def _runs(each: _Checked) -> str:
    return "1 run" if each.runs == 1 else f"{each.runs} runs"


def _broken(each: _Checked) -> list[str]:
    """A broken assertion, with what the first run that broke it tells."""
    return [
        f"broken: {each.name}, in {each.broken} of {_runs(each)}, the first:",
        *(f"    {line}" for line in each.first),
    ]
