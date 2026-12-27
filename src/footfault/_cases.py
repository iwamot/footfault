"""Runs of code with one of its outside calls failing at a time."""

from __future__ import annotations

import asyncio
import builtins
import inspect
import itertools
import os
import re
import reprlib
import sys
import sysconfig
import threading
import warnings
import weakref
from collections import Counter, deque
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    Callable,
    Coroutine,
    Generator,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from collections.abc import Set as AbstractSet
from concurrent.futures import Executor, Future, ThreadPoolExecutor, wait
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    AsyncExitStack,
    ExitStack,
    asynccontextmanager,
    contextmanager,
    suppress,
)
from dataclasses import dataclass, field, replace
from functools import WRAPPER_ASSIGNMENTS, cache, cached_property, partial
from pathlib import Path
from sys import _getframe
from types import (
    AsyncGeneratorType,
    BuiltinFunctionType,
    BuiltinMethodType,
    ClassMethodDescriptorType,
    CodeType,
    FrameType,
    FunctionType,
    GetSetDescriptorType,
    MethodDescriptorType,
    MethodType,
    MethodWrapperType,
    ModuleType,
    TracebackType,
    WrapperDescriptorType,
)
from typing import Literal, ParamSpec, Protocol, TypeVar, cast, overload
from weakref import ref

from footfault._held import (
    WRITTEN_IN_C,
    Holder,
    bound_to,
    holders,
    is_fixed,
    is_same_call,
)
from footfault._held import own as _own
from footfault._ours import OURS, THEIRS, WORKING, ours
from footfault._outside import Made, Outside, called, unwatch, watch
from footfault._paths import Path as _Path
from footfault._paths import Paths, in_library

_Wait = Literal["await", "enter", "enter async", "either"]
# A file, a line of it, and the function the line is in.
_Line = tuple[str, int, str]
# How many tries of one call a run fails before it lets the next through. Code
# gives up long before, or never does, as when it polls until it is stopped.
_MOST_TRIES = 100


@dataclass(frozen=True)
class Failure:
    """
    One way a call fails: `act` stands in for the call when it fails.

    A failure with `when` is one only of the calls it holds for, as of one
    program among those a function runs. It is called with the arguments of
    each call, and the others neither fail nor get a run of their own.
    """

    label: str
    act: Callable[..., object]
    when: Callable[..., object] | None = None

    def __str__(self) -> str:
        return self.label


def raises(
    make: Callable[[], BaseException],
    *,
    when: Callable[..., object] | None = None,
) -> Failure:
    """
    A failure that raises the exception `make` builds.

    Args:
        make (Callable[[], BaseException]): Builds a fresh exception each
            time the call fails.
        when (Callable[..., object] | None): Fail only the calls it holds
            for. It is called with their arguments.

    Returns:
        Failure: The failure, labelled with the exception's repr.
    """

    if isinstance(make, BaseException):
        raise TypeError(
            f"`raises` takes what builds the exception, as each run needs a new one:"
            f" `raises(lambda: {make!r})`."
        )
    try:
        label = repr(make())
    except TypeError as error:
        if isinstance(make, type):
            error.add_note(
                f"footfault: `{make.__name__}` cannot be made without arguments. Give"
                f" `raises` a function that makes it: `raises(lambda:"
                f" {make.__name__}(...))`."
            )
        raise
    return Failure(label, _Raises(make), when)


def returns(
    label: str,
    make: Callable[[], object],
    *,
    when: Callable[..., object] | None = None,
) -> Failure:
    """
    A failure the call reports in what it returns, such as an exit code.

    Args:
        label (str): How the failure is named in a case.
        make (Callable[[], object]): Builds what the call returns when it
            fails, or what a stream gives in place of its item.
        when (Callable[..., object] | None): Fail only the calls it holds
            for. It is called with their arguments.

    An exception `make` raises is a mistake in the test, not a failure of
    the call: it ends the runs, even if the code catches it.

    Returns:
        Failure: The failure.
    """
    return Failure(label, _Builds(make), when)


@dataclass(frozen=True, eq=False)
class _Raises:
    """Raises what `make` builds, whatever the arguments of the call."""

    make: Callable[[], BaseException]

    def __call__(self, *_: object, **__: object) -> object:
        __tracebackhide__ = True
        raise self.make()


@dataclass(frozen=True, eq=False)
class _Builds:
    """Gives what `make` builds, whatever the arguments of the call."""

    make: Callable[[], object]

    def __call__(self, *_: object, **__: object) -> object:
        __tracebackhide__ = True
        return self.make()


# Compared by identity: two boundaries of one call are still two.
@dataclass(frozen=True, eq=False)
class Boundary:
    """
    A call that reaches the outside world, and how it is answered.

    `call` is the function or the method itself, such as `subprocess.run` or
    `client.send`. While a run goes, it is replaced wherever a module, a class
    or an instance holds it by a stand-in that records each call and answers it
    with `answer`, unless it is the call that run fails, which `failures` answers
    instead. Without `answer`, the call itself answers, such as a fake's own
    method or a real part that runs in the test.

    A method of an instance, as `client.send`, is that of this instance alone. A
    method of a class, as `Client.send`, is that of every instance, which
    `answer` and the failures get as the first argument.

    What a call does itself to answer or to fail, such as calling another
    boundary, is neither recorded nor failed. Code that it calls back is.

    A boundary that is an `async def` gets a stand-in that is one too, and
    `answer` or a failure may give a plain value or an awaitable. A boundary
    that is an async generator function is a stream: `answer` gives an
    async iterable, and each item taken from the stream, as well as the
    step that finds it has ended, counts as a call of its own. Closing the
    stream closes the answer, as does a failure that raises.
    """

    call: Callable[..., object] | property | cached_property[Callable[..., object]]
    answer: Callable[..., object] | None = None
    failures: Sequence[Failure] = ()

    @cached_property
    def _chooses(self) -> bool:
        """Whether some of its failures are only of the calls their `when` holds
        for."""
        return any(failure.when is not None for failure in self.failures)

    def __post_init__(self) -> None:
        given = self.failures
        if not isinstance(given, Sequence) or not all(
            isinstance(failure, Failure) for failure in given
        ):
            raise TypeError(
                "`failures` takes a list of what `raises`, `returns` and `Failure`"
                f" give, as `failures=[raises(OSError)]` does, and not {given!r}."
            )

    @cached_property
    def _home(self) -> Holder:
        """The place it is named by, where code reaches it."""
        _find([self])
        return self._home

    @property
    def name(self) -> str:
        """The name of the call, as `put` for `Bucket.put`."""
        return self._home[1]

    def __str__(self) -> str:
        owner, name = self._home
        return f"{_own_text(owner, '__name__') or type(owner).__name__}.{name}"


@dataclass(frozen=True, repr=False)
class Call:
    """
    One call a run made: its boundary, its arguments, for a stream which
    of its steps it was, counted from 0, and the failure it met.

    `failure` is None for a call that was answered. A call that met a
    failure is one the run failed, whether the code then recovered, such as
    by a retry, or not.
    """

    boundary: Boundary
    args: tuple[object, ...]
    kwargs: dict[str, object]
    step: int | None = None
    failure: Failure | None = None
    # The failures it can meet: those of its boundary whose `when` holds.
    _ways: Sequence[Failure] = field(default=(), repr=False, compare=False)
    # The lines that led to it and the task that made it, where they are asked
    # for.
    _lines: tuple[_Line, ...] = field(default=(), repr=False, compare=False)
    _task: ref[asyncio.Task[object]] | None = field(
        default=None, repr=False, compare=False
    )

    def __str__(self) -> str:
        step = "" if self.step is None else f" step {self.step}"
        return f"{self.boundary}({_shown_arguments(self)}){step}"

    def __repr__(self) -> str:
        met = "" if self.failure is None else f" failing with {self.failure}"
        return f"<Call to {self}{met}>"


@dataclass(frozen=True)
class _Tries:
    """How the tries of a call are known, from the first two: by the lines of the
    code they are made from, and by the arguments those have in common."""

    # The first try after the one that failed first.
    at: int
    lines: tuple[_Line, ...]
    args: tuple[int, ...]
    kwargs: tuple[str, ...]
    # Whether the two were given the same arguments throughout. A call given them
    # as well is a try from any line, as the last one after a loop is. A call with
    # no arguments could be any other one, so its tries are known by their lines.
    alike: bool


@dataclass(frozen=True)
class _Start:
    """A call a run fails, and, with `tries`, fails again each time the code
    tries it again. With `every`, each later call to its boundary fails too."""

    at: int
    failure: Failure
    tries: _Tries | None = None
    # How many calls from it on this can fail, of the run with nothing failing.
    every: int = 0

    @property
    def most(self) -> int:
        """How many calls it fails before it lets the code through."""
        return _MOST_TRIES * max(self.every, 1)

    @property
    def planned(self) -> tuple[int, ...]:
        """The positions of the calls it fails that the run it is planned from
        made."""
        return (self.at,) if self.tries is None else (self.at, self.tries.at)


@dataclass
class Case[R]:
    """
    One run: the calls it made, which failed and how, and its result.

    `failed_call` and `failure` tell of the call it failed first. It may have
    failed others too, which `failed_calls` tells: each later try of that
    call, or a call the code makes only once something has failed.
    """

    # The position in `calls` of the call it failed first.
    _failed_at: int | None = field(default=None, repr=False)
    failure: Failure | None = None
    calls: list[Call] = field(default_factory=list)
    # What the target returned, once its run has ended; a case is yielded only
    # then.
    result: R = field(default_factory=lambda: cast("R", None))
    # The calls it is to fail, in order.
    _starts: list[_Start] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    # How many tries each of them has failed, and those it let through at last.
    _tried: Counter[int] = field(
        default_factory=Counter, init=False, repr=False, compare=False
    )
    _let_through: list[int] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    # The call the run it is planned from made at each position it fails, so
    # a run that makes another call there does not fail that one.
    _planned: dict[int, tuple[Boundary, int | None]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _boundaries: Sequence[Boundary] = field(
        default=(), init=False, repr=False, compare=False
    )
    # The code that a call to a boundary runs, which is not under test.
    _outsiders: set[CodeType] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    # What mistakes in the test raised from a call, which the code under test may
    # have caught: an answer that could not take the arguments, or a `make` of
    # `returns` that raised.
    _mistakes: list[Exception] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    # The lines that led to each call that met a failure, by its position.
    _led_to: dict[int, list[_Line]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # The lines that led to its calls, those of calls made alike kept once.
    _alike: dict[tuple[_Line, ...], tuple[_Line, ...]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # How the code waits for what each call gave, by its position, where the
    # call does nothing until then, in this run and in the one it is planned
    # from.
    _waits: dict[int, _Wait] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _planned_waits: dict[int, _Wait] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # The paths it took through the code.
    _paths: set[_Path] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    # The outside calls it made, where they are asked for.
    _outside: Outside | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @property
    def failed_call(self) -> Call | None:
        """The call this run failed first; None for the run with none failing."""
        return None if self._failed_at is None else self.calls[self._failed_at]

    @property
    def failed_calls(self) -> list[Call]:
        """Every call that met a failure, in the order made."""
        return [call for call in self.calls if call.failure is not None]

    def calls_to(self, boundary: Boundary | str) -> list[Call]:
        """
        The calls to one boundary, in the order made: those that met a failure
        and those that did not. Each step of a stream is one.

        Args:
            boundary (Boundary | str): The boundary, or its name, which finds
                the calls to every boundary of that name.

        Returns:
            list[Call]: The calls; empty when the run made none.

        Raises:
            ValueError: No boundary given to `cases` is that one, or has that
                name.
        """
        if not any(boundary in (each, each.name) for each in self._boundaries):
            names = ", ".join(sorted({repr(each.name) for each in self._boundaries}))
            raise ValueError(
                f"No boundary given to `cases` is {boundary}. Those given have the"
                f" names {names}."
            )
        return [
            call
            for call in self.calls
            if boundary in (call.boundary, call.boundary.name)
        ]

    def failed(self, boundary: Boundary | str) -> list[Call]:
        """
        The calls to one boundary that met a failure, in the order made.

        Args:
            boundary (Boundary | str): The boundary, or its name, which finds
                the calls to every boundary of that name.

        Returns:
            list[Call]: The calls; empty when none of them failed.

        Raises:
            ValueError: No boundary given to `cases` is that one, or has that
                name.
        """
        return [call for call in self.calls_to(boundary) if call.failure is not None]

    def __str__(self) -> str:
        return _named_run(self, str)

    def explain(self) -> str:
        """
        What happened in the run, in a few lines.

        For a run that failed a call, this is what pytest shows when a test
        fails looking at the case: the call and its failure, the lines of code
        that made it, the calls made after it, and what the target returned.
        For the run with none failing, it lists every call, which are those
        the other runs fail, the boundaries it did not call, and what it called
        outside the process that is not among them, such as a file it opened.

        Returns:
            str: The text.
        """
        lines = [str(self), *_story(self, _here())]
        if self._failed_at is None:
            here = _here()
            for at, call in enumerate(self.calls):
                place = _place(call._lines, here)
                lines.append(
                    f"call #{at} to {call}"
                    + ("" if place is None else f" at {place}")
                    + ("" if call._ways else " (has no failure)")
                )
            called = {call.boundary for call in self.calls}
            missed = [str(each) for each in self._boundaries if each not in called]
            if missed:
                lines.append(f"not called: {', '.join(missed)}")
            lines += [f"not among the boundaries: {each}" for each in _beyond(self)]
        return "\n".join(
            [*lines, f"the target returned {_brief(self.result, _RESULT)}"]
        )

    # pytest shows an assertion message that is not a string by its repr,
    # so a case passed as one names its run only if its repr does.
    __repr__ = __str__


def _named_run[R](case: Case[R], named: Callable[[Call], str] | None = None) -> str:
    named = named or _named_call
    failing = [
        f"call #{start.at} to {named(case.calls[start.at])}"
        f"{' and every one after it' if start.every else ''} failing with"
        f" {start.failure}{_how_often(case, start)}"
        for start in case._starts
        if start.at < len(case.calls)
    ]
    return ", then ".join(failing) or "no call failing"


def _how_often[R](case: Case[R], start: _Start) -> str:
    if start.every:
        let_through = start.at in case._let_through
        return f", and let through after {start.most} calls" if let_through else ""
    if start.tries is None:
        return ""
    if start.at in case._let_through:
        return f" on {_MOST_TRIES} tries, and let through after them"
    return " on every try"


class RunsDiffer(Exception):
    """
    A run made other calls than the run it was planned from.

    A run fails a call by its position, so it fails the call meant only if,
    up to that position, it makes the same calls in the same order as the
    run the position was taken from: the run with no call failing, or, for a
    call that only a failure brings about, a run with that failure.
    """


class NoBoundaryCalled(Exception):
    """
    The run with no call failing made no call that can fail.

    It leaves no call to fail, so the runs would test nothing. A boundary
    replaces the call where it is held, and code that looks the call
    up somewhere else, such as on the module it imported the call into,
    goes past it.
    """


@overload
def cases[R](
    target: Callable[[], Coroutine[object, object, R]],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = ...,
    real_threads: bool = ...,
) -> Iterator[Case[R]]: ...


@overload
def cases[R](
    target: Callable[[], R],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = ...,
    real_threads: bool = ...,
) -> Iterator[Case[R]]: ...


def cases(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = lambda: None,
    real_threads: bool = False,
) -> Iterator[Case[object]]:
    """
    Run `target` with no call failing, then once per call and failure.

    The first case is the run with every call answered. Each later case
    fails one call of that first run, in one of the ways its boundary
    lists, and answers the rest. A target that returns a coroutine is run
    to its end on a new event loop, so the cases are taken from code that
    is not itself running on one. Work the coroutine hands to a thread
    through the loop's default executor, as `asyncio.to_thread` does, runs
    to its end when it is handed, before anything else does, so that it
    makes its calls in the same order every run, unless `real_threads` is
    given. What it raises comes out where it is awaited, as from a thread.

    The cases failing one call are followed by those that fail what the code
    does about it. A call the failure brought about is one left over once the
    calls after the failure are matched with those the run it is planned from
    made after the same point. Calls match when they are to one boundary and
    made from the same lines of the code, whatever their arguments: those of
    the task that met the failure in order, and those of others by their
    number.

    - Where such a call tries the failed one again, one more run fails it on
      every try, until the code gives up. After 100 tries the next is let
      through, as code that never gives up would not end.
    - Where it is another, such as a clean-up or a note saying the call
      failed, it is failed as well, in each way it can fail, when the run took
      the code down a path that no run before it had, or is the first to call
      that boundary. After any other run that fails one call, it is failed in
      the first way it can, and in the others if that takes a new path.

    This goes on from the runs it adds, so a run can fail any number of calls,
    and ends once no run takes a new path.

    Calls that have nothing to do with each other are failed together only
    when they are to one boundary. Where the code goes on to others after one fails,
    one more run fails the first call after which it does and every one after
    it, in one way, and in the others if that takes a new path.

    Each case is yielded as soon as its run ends, so state the run left
    behind can be checked before the next run starts.

    Every run must make the same calls in the same order as the run it is
    planned from, up to the call it fails; one that does not would fail
    some other call, so `cases` raises `RunsDiffer` instead. A run with no
    call failing that calls none of the boundaries, or none of those that
    list failures when some do, leaves nothing to fail, so `cases` raises
    `NoBoundaryCalled` rather than yield it alone.

    Args:
        target (Callable[[], object]): Runs the code under test.
        boundaries (Sequence[Boundary]): The calls to answer and fail.
        before (Callable[[], object]): Runs ahead of every run, to forget
            what an earlier run left behind, such as a cache; `restores`
            makes one that puts fakes back as they were. Its calls go to
            the real boundaries: they are not the run's, and none fails.
        real_threads (bool): Run work a coroutine hands to a thread
            alongside the loop, for code that waits on the loop meanwhile.

    Returns:
        Iterator[Case]: The runs, the one with no call failing first.

    Raises:
        RunsDiffer: A run made other calls, up to the one it was to fail,
            than the run it was planned from.
        NoBoundaryCalled: The run with no call failing called none of the
            boundaries, or none of those that list failures.
        ValueError: Two boundaries name the same call, or one names
            `object.__new__`, before anything runs.
        TypeError: `before` gave a coroutine, before the target runs, or an
            answer does not take the arguments of a call, whether or not the
            code under test caught what that raised.
        RuntimeError: A run starts while another is going on in the
            process, before it replaces any call, or other tools have taken
            every place `sys.monitoring` has for one.
        BaseException: What escapes `target`, or stops it, as Ctrl-C does,
            with notes naming the case and where its failed calls were made.

    Warns:
        RuntimeWarning: The cases are dropped with none of them taken, so
            nothing ran, as when a test calls `cases` without looping over
            what it gives.
    """
    started: list[bool] = []
    runs = _followed(_cases(target, boundaries, before, real_threads, started))
    weakref.finalize(runs, _warn_unless, started, *_called_from()).atexit = False
    return runs


def _called_from() -> tuple[str, int]:
    """The file and line `cases` is called from. A frame kept by `cases` itself
    would keep the runs from going as soon as they are dropped."""
    frame = inspect.currentframe()
    for _ in range(2):
        frame = frame and frame.f_back
    return (
        ("<unknown>", 0)
        if frame is None
        else (frame.f_code.co_filename, frame.f_lineno)
    )


def _warn_unless(started: list[bool], filename: str, line: int) -> None:
    if not started:
        warnings.warn_explicit(
            "The cases of `cases` were never taken, so nothing ran: loop over"
            " them, as `for case in cases(...)` does.",
            RuntimeWarning,
            filename,
            line,
        )


def _cases(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    before: Callable[[], object],
    real_threads: bool,
    started: list[bool],
) -> Generator[Case[object]]:
    __tracebackhide__ = True
    started.append(True)
    for boundary in boundaries:
        if boundary.call is object.__new__:
            # Python does not let a class go back to it once it is replaced.
            raise ValueError(
                "A boundary is `object.__new__`, which cannot be put back. Give"
                " the `__init__` of the class instead."
            )
    for one, other in itertools.combinations(boundaries, 2):
        # The later of two would replace the earlier, which no run would
        # call or fail.
        if is_same_call(one.call, other.call):
            raise ValueError(
                f"{other} is given as a boundary more than once. One function that"
                " is held under two names is one call: give each name a function of"
                " its own."
            )
    places: list[_Known] = []

    def run(case: Case[object], plan: _Plan | None = None) -> Case[object]:
        __tracebackhide__ = True
        # Runs that overlap would replace the same calls and put back each
        # other's stand-ins, so one is refused rather than waited for.
        if not _RUNNING.acquire(blocking=False):
            raise RuntimeError(
                "Another run of `cases` is going on in this process. Runs"
                " replace calls every part of the process sees, so they go"
                " one at a time."
            )
        try:
            return _run(target, boundaries, before, real_threads, case, plan, places)
        finally:
            _RUNNING.release()

    happy = Case[object]()
    happy._outside = Outside(_run.__code__)
    happy = run(happy)
    # Boundaries that only answer are left out when some list failures.
    failing = [boundary for boundary in boundaries if boundary.failures]
    looked_for = failing or list(boundaries)
    called = {call.boundary for call in happy.calls}
    if called & set(failing) and not any(call._ways for call in happy.calls):
        raise NoBoundaryCalled(
            "In the run with no call failing, the `when` of no failure held for any"
            " call. It is called with the arguments of the call, which start with"
            " the instance for a method of a class."
        )
    if not called & set(looked_for):
        beyond = [f"\n  {each}" for each in _beyond(happy)]
        instead = "".join([" It called these:", *beyond]) if beyond else ""
        if not boundaries:
            raise NoBoundaryCalled(
                "No boundary is given, so there is no call to fail." + instead
            )
        missed = looked_for if happy.calls else boundaries
        names = ", ".join(str(boundary) for boundary in missed)
        raise NoBoundaryCalled(
            f"The run with no call failing called none of {names}."
            + _why_missed(target, missed, happy.result)
            + instead
        )
    yield _shown(happy)
    paths = set(happy._paths)
    reached = {_key(call) for call in happy.calls}
    # The runs failing one call come first, so a promise that one failure breaks
    # is seen broken by that one alone.
    plans = deque(
        _Plan(happy, position, [_Start(position, failure)])
        for position, call in enumerate(happy.calls)
        for failure in call._ways
    )
    # These come last, when the runs before them have shown most of the paths: those
    # that fail the calls the code goes on to after a failure, by where the calls
    # that can meet it are; and what no new path led to.
    together: dict[tuple[int, ...], list[_Plan]] = {}
    probes: deque[_Plan] = deque()
    while plans or together or probes:
        if plans:
            plan = plans.popleft()
        elif together:
            first, *left = _most_of_each_way(together.pop(min(together)))
            plan = replace(first, left=tuple(left))
        else:
            plan = probes.popleft()
        case = Case[object](plan.starts[0].at, plan.starts[0].failure)
        case._starts = plan.starts
        case = run(case, plan)
        new_path = not case._paths <= paths
        if new_path:
            plans.extend(plan.left)
        for following in _next_plans(plan, case, new_path, reached):
            (probes if following.probe else plans).append(following)
        for alike, every in _every(happy, plan, case):
            together.setdefault(alike, []).append(every)
        paths |= case._paths
        reached |= {_key(call) for call in case.calls}
        yield _shown(case)
        del case


def _every(
    happy: Case[object], plan: _Plan, case: Case[object]
) -> Iterator[tuple[tuple[int, ...], _Plan]]:
    """The run that fails the call `case` failed and every one to the boundary after
    it, where the code went on to others it would have made anyway, with where all
    those alike are. Where it did not, failing them too changes nothing."""
    start = plan.starts[0]
    if len(plan.starts) > 1 or start.every:
        return

    def alike(calls: Sequence[Call]) -> list[int]:
        return [
            at
            for at, call in enumerate(calls)
            if _key(call) == _key(happy.calls[start.at]) and start.failure in call._ways
        ]

    planned = alike(happy.calls)
    if planned[-1] == start.at:
        return
    brought_about = _brought_about(plan.from_run, case, plan.at)
    if start.tries is None and any(
        _made_at(case.calls[at]) == _made_at(case.calls[start.at])
        for at in brought_about
    ):
        # The run in which every try fails tells whether it goes on.
        return
    if not any(
        at > plan.at and at not in brought_about and case.calls[at].failure is None
        for at in alike(case.calls)
    ):
        return
    every = sum(at >= start.at for at in planned)
    yield (
        tuple(planned),
        _Plan(happy, start.at, [replace(start, tries=None, every=every)]),
    )


def _most_of_each_way(plans: Sequence[_Plan]) -> list[_Plan]:
    """The plan that fails the most calls for each way they fail, those that fail
    more of them first, and of those that fail as many, the way listed first."""

    def order(plan: _Plan) -> tuple[int, int]:
        ways = plan.from_run.calls[plan.at]._ways
        return plan.at, ways.index(plan.failure)

    most: dict[int, _Plan] = {}
    for plan in sorted(plans, key=order):
        most.setdefault(id(plan.failure), plan)
    return list(most.values())


def _next_plans(
    plan: _Plan, case: Case[object], new_path: bool, reached: AbstractSet[object]
) -> Iterator[_Plan]:
    """The runs that fail what `case`, run as `plan` has it, did about what it
    failed. `reached` are the boundaries the runs before it called, which tell what
    is new where the code is installed as a library, whose paths are not followed."""
    found = [
        (at, case.calls[at])
        for at in _brought_about(plan.from_run, case, plan.at)
        # A try already fails, or was let through.
        if case.calls[at].failure is None
    ]
    if not found:
        return
    # The runs to come need to know which calls it made, and not what was in
    # them, which can be large.
    kept = _without_contents(case)
    tried: set[int] = set()
    for at, call in found:
        nth = next(
            (
                nth
                for nth, start in enumerate(plan.starts)
                if _made_at(case.calls[start.at]) == _made_at(call)
            ),
            None,
        )
        if nth is None:
            ways = [
                _Plan(kept, at, [*plan.starts, _Start(at, failure)])
                for failure in call._ways
            ]
            if new_path or _key(call) not in reached:
                yield from ways
            elif ways and len(plan.starts) == 1 and not plan.starts[0].every:
                # What failing it leads to can depend on what the code holds by
                # then, which no path has told yet.
                yield replace(ways[0], probe=True, left=tuple(ways[1:]))
            continue
        start = plan.starts[nth]
        fails_again = start.tries is not None or start.every
        if nth in tried or fails_again or start.failure not in call._ways:
            continue
        tried.add(nth)
        again = replace(start, tries=_tries(case.calls[start.at], call, at))
        yield _Plan(kept, at, [*plan.starts[:nth], again, *plan.starts[nth + 1 :]])


def _made_at(call: Call) -> tuple[object, ...]:
    """What the tries of a call have in common: the boundary, with the step of a
    stream, and the lines of the code that led to it."""
    return (*_key(call), _code_lines(call._lines))


@cache
def _is_code(file: str) -> bool:
    return _whose(file) == "code"


def _code_lines(lines: Iterable[_Line]) -> tuple[_Line, ...]:
    return tuple(line for line in lines if _is_code(line[0]))


def _tries(first: Call, second: Call, at: int) -> _Tries:
    args = tuple(
        nth
        for nth, (one, other) in enumerate(zip(first.args, second.args, strict=False))
        if _equal(one, other)
    )
    kwargs = tuple(
        name
        for name, value in second.kwargs.items()
        if name in first.kwargs and _equal(first.kwargs[name], value)
    )
    given = _given(first)
    alike = given == _given(second) == (len(args), set(kwargs)) and given != (0, set())
    return _Tries(at, _code_lines(second._lines), args, kwargs, alike)


def _given(call: Call) -> tuple[int, set[str]]:
    return len(call.args), set(call.kwargs)


def _equal(one: object, other: object) -> bool:
    # What `==` gives can be other than a bool, as with an array, and one of
    # other sizes can raise.
    with suppress(Exception):
        return one is other or (one == other) is True
    return False


def _without_contents(case: Case[object]) -> Case[object]:
    kept = Case[object](case._failed_at, case.failure)
    lines = cache(_code_lines)
    kept.calls = [
        Call(
            call.boundary,
            (),
            {},
            call.step,
            _ways=call._ways,
            _lines=lines(call._lines),
            _task=call._task,
        )
        for call in case.calls
    ]
    kept._waits = case._waits
    kept._starts = case._starts
    return kept


# The case a test is looking at, or was as it left the loop over the cases.
_LATEST: list[Case[object]] = []


class _Tally:
    """The runs a test looked at, and how many failed a call to each boundary
    that can fail: a test that passes says nothing of what it tried."""

    def __init__(self) -> None:
        self.runs = 0
        # By name, as the boundaries would keep alive what they are of.
        self.failed: Counter[str] = Counter()
        # What the runs called that is no boundary, each once.
        self.beyond: dict[str, None] = {}
        # Each promise `check` was given, with the runs it was checked on.
        self.promises: list[tuple[str, int]] = []
        # The calls let through, with after how many tries, each once.
        self.let_through: dict[str, None] = {}

    def clear(self) -> None:
        self.runs = 0
        self.failed.clear()
        self.beyond.clear()
        self.promises.clear()
        self.let_through.clear()

    def count(self, case: Case[object]) -> None:
        if case._failed_at is None:
            self.failed.update(
                {str(each): 0 for each in case._boundaries if each.failures}
            )
            self.beyond.update(dict.fromkeys(_beyond(case, given=False)))
        self.runs += 1
        for start in case._starts:
            self.failed[str(case.calls[start.at].boundary)] += 1
        for start in case._starts:
            if start.at not in case._let_through:
                continue
            place = _place(case._led_to[start.at], _here())
            self.let_through[
                f"{start.most} {'calls' if start.every else 'tries'}:"
                f" {case.calls[start.at].boundary}"
                f"{'' if place is None else f' at {place}'}"
            ] = None


_TALLY = _Tally()


def _followed(runs: Generator[Case[object]]) -> Generator[Case[object]]:
    __tracebackhide__ = True
    for case in runs:
        _LATEST[:] = [case]
        _TALLY.count(case)
        yield case
        _LATEST.clear()


def name_latest(error: BaseException, here: Path) -> None:
    """Note on what a test raised which case it was looking at, unless its
    message is that case, and what happened in its run, with paths from
    `here`."""
    for case in _LATEST:
        # As the message, alone or first of a tuple, it comes first already.
        said = isinstance(error, AssertionError) and str(error).lstrip("(")
        if not said or not said.startswith(str(case)):
            error.add_note(f"footfault: {case}")
        for line in _story(case, here):
            error.add_note(f"footfault: {line}")
        error.add_note(f"footfault: the target returned {_brief(case.result, _RESULT)}")


def _tell(error: BaseException, case: Case[object]) -> None:
    """Note on what ended a run which run it was, and what happened in it. The
    calls it replaced are back by then."""
    for line in (str(case), *_story(case, _here())):
        error.add_note(f"footfault: {line}")


def _here() -> Path | None:
    # The run may have left a directory that is gone.
    with suppress(OSError):
        return Path.cwd()
    return None


def _story[R](case: Case[R], here: Path | None) -> Iterator[str]:
    """Where the calls a run failed were made, and the calls it went on to."""
    failed = [start.at for start in case._starts if start.at < len(case.calls)]
    for at, until in itertools.pairwise([*failed, len(case.calls)]):
        # A line each, the nearest first: together they outrun a terminal.
        for nth, place in enumerate(_places(case._led_to.get(at, []), here)):
            yield f"    from {place}" if nth else f"call #{at} was made at {place}"
        later = [
            f"{call} (failed)" if call.failure is not None else str(call)
            for call in case.calls[at + 1 : until]
        ]
        if len(later) > 6:
            # How it began and how it ended tell the most.
            later[3:-2] = [f"{len(later) - 5} more"]
        if later or until == len(case.calls):
            yield f"after that: {', '.join(later) or 'no more calls'}"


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


def _shown_arguments(call: Call) -> str:
    """The arguments the code gave, as many as fit on a line with the rest."""
    given = call.args
    owner, name = call.boundary._home
    if isinstance(owner, type) and given:
        held = inspect.getattr_static(owner, name, None)
        first = given[0]
        kind = first if isinstance(first, type) else type(first)
        if not isinstance(held, staticmethod) and issubclass(kind, owner):
            # What the call is bound to.
            given = given[1:]
    named = [f"{name}={_brief(value)}" for name, value in call.kwargs.items()]
    shown: list[str] = []
    room = 80
    for said in [*map(_brief, given), *named]:
        room -= len(said) + 2
        if shown and room < 0:
            return ", ".join([*shown, "..."])
        shown.append(said)
    return ", ".join(shown)


def _place(lines: Sequence[_Line], here: Path | None) -> str | None:
    """The nearest line of those that `_places` gives."""
    return next(iter(_places(lines, here, most=1)), None)


def _places(lines: Sequence[_Line], here: Path | None, most: int = 3) -> list[str]:
    """Where a call was made: the nearest lines of the code under test or its
    tests, or, where only a library's led to the call, as in a task it started,
    the nearest of those."""
    for wanted in ("code", "library"):
        found: list[str] = []
        for file, line, function in lines:
            if _whose(file) == wanted:
                path = Path(file)
                if here is not None and path.is_relative_to(here):
                    path = path.relative_to(here)
                found.append(f"{path}:{line} in {function}")
                if len(found) == most:
                    break
        if found:
            return found
    return []


# Where the system keeps what programs read, such as time zones and certificates.
_SYSTEM = ("/etc/", "/proc/", "/sys/", "/usr/")


def _beyond[R](case: Case[R], *, given: bool = True) -> list[str]:
    """What a run called outside the process that is not among its boundaries, by
    the nearest line of the code under test, or of a library where none of its
    lines led to it."""
    here = _here()
    found: dict[str, str] = {}
    outside = case._outside or Outside(_run.__code__)
    for steps, call in list(outside.calls.items()):
        whose = [_whose(step.file) for step in steps]
        if any(
            # Made by a boundary's call, to import a module, to show the lines
            # of a traceback, or to measure coverage.
            step.module in (__name__, "linecache", "traceback")
            or step.module.startswith("coverage.")
            or step.file.startswith("<frozen importlib")
            for step in steps
        ) or _comes_along(call):
            continue
        kinds = ("code",) if steps in outside.apart else ("code", "library")
        at = next((whose.index(each) for each in kinds if each in whose), None)
        # A file opened by its number was opened by its name before.
        if at is None or isinstance(call.given, int):
            continue
        step = steps[at]
        name = called(steps, at, call.event)
        place = _place([(step.file, step.line, step.code.co_name)], here)
        found.setdefault(
            f"{name} at {place}",
            f"{name}({_brief(call.given)}) at {place}"
            if given
            else f"{name} at {place}",
        )
    return list(found.values())


def _comes_along(call: Made) -> bool:
    """Whether a call uses a device, or reads a file of the system, of Python or
    of a library."""
    if not isinstance(call.given, str | bytes | os.PathLike):
        return False
    path = os.path.realpath(os.fsdecode(call.given))
    return path.startswith("/dev/") or (
        call.only_reads and (path.startswith(_SYSTEM) or _whose(path) != "code")
    )


def _directories(*names: str) -> tuple[str, ...]:
    paths = sysconfig.get_paths()
    return tuple(os.path.realpath(paths[name]) + os.sep for name in names)


@cache
def _python() -> tuple[str, ...]:
    """Where Python and footfault are."""
    return (
        *_directories("stdlib", "platstdlib"),
        str(Path(os.path.realpath(__file__)).parent) + os.sep,
    )


def _whose(file: str) -> Literal["code", "library", "python"]:
    """Whose a file is; footfault's own counts as Python's."""
    path = os.path.realpath(file)
    # An installed file can be a link to one kept elsewhere.
    if in_library(file) or in_library(path):
        return "library"
    if path.startswith(_python()) or file.startswith("<"):
        return "python"
    return "code"


def forget_latest() -> None:
    """Leave no case for a later test to be taken for looking at, or to count."""
    _LATEST.clear()
    _TALLY.clear()


def tally() -> str | None:
    """What the test tried since then, if it looked at any case."""
    if not _TALLY.runs:
        return None
    said = ", ".join(f"{name} x{times}" for name, times in _TALLY.failed.items())
    runs = "1 run" if _TALLY.runs == 1 else f"{_TALLY.runs} runs"
    beyond = list(_TALLY.beyond)
    if len(beyond) > 3:
        beyond[3:] = [f"{len(beyond) - 3} more"]
    return f"{runs}, failing {said or 'nothing'}" + (
        f"; not among the boundaries: {', '.join(beyond)}" if beyond else ""
    )


def count_promise(name: str, runs: int) -> None:
    """Keep how many runs a promise was checked on, for `promises` to tell."""
    _TALLY.promises.append((name, runs))


def promises() -> list[str]:
    """Each promise the test checked since then, with how many runs it was
    checked on: one that leaves most runs out may leave out too many."""
    return [
        f"checked on {'1 run' if runs == 1 else f'{runs} runs'}: {name}"
        for name, runs in _TALLY.promises
    ]


def let_through() -> list[str]:
    """Each call the runs since then stopped failing though the code went on
    trying it: what it does as it gives up, if it does, was not reached."""
    return [f"let through after failing {each}" for each in _TALLY.let_through]


def _why_missed(
    target: Callable[[], object], missed: Sequence[Boundary], result: object
) -> str:
    """What to change, for the likely reasons the run did not call any of
    `missed`."""
    if inspect.isgenerator(result) or inspect.isasyncgen(result):
        taking = "list(...)" if inspect.isgenerator(result) else "[... async for ...]"
        return (
            " The target gave a generator, which runs nothing until its items"
            f" are taken: take them in the target, as `{taking}` does."
        )
    for boundary in missed:
        if _function_of(target) is _function_of(boundary.call):
            return (
                f" The target is {boundary} itself, got before the run"
                " replaced it: have the target look it up as it runs, as"
                f" `lambda: owner.{boundary.name}()` does."
            )
        owner, name = boundary._home
        call = boundary.call
        if isinstance(call, WRITTEN_IN_C) and is_fixed(call.__objclass__):
            return (
                f" Python lets no one change {call.__objclass__.__name__}, so {name}"
                " is replaced on its subclasses alone. Have the code under test use"
                " one, or replace a call the code reaches it through, such as what"
                " makes it."
            )
        if (
            name.startswith("__")
            and name.endswith("__")
            and not isinstance(owner, type | ModuleType)
        ):
            return (
                f" Python looks `{name}` up on the class of an object it"
                f" calls it for, so give `{type(owner).__name__}.{name}`."
            )
    return (
        " The code under test may reach another function, or keep this one where"
        " it is not replaced: in a variable, a container, a default argument, or"
        " a `partial` made before the run."
    )


def _function_of(call: object) -> object:
    """The function under a method, a class method or a static method."""
    return getattr(call, "__func__", call)


def _refuse_in_a_loop(coroutine: Coroutine[object, object, object]) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    coroutine.close()
    raise RuntimeError(
        "The target gave a coroutine while an event loop is running, and"
        " `cases` runs it on a loop of its own. Call `cases` from a test that"
        " is not async."
    )


def _shown[R](case: Case[R]) -> Case[R]:
    """A copy of `case` to yield, so that what is done to it leaves the runs
    still to come as they were planned."""
    shown = replace(case, calls=list(case.calls))
    shown._boundaries = case._boundaries
    shown._led_to = case._led_to
    shown._outside = case._outside
    shown._starts = case._starts
    shown._let_through = case._let_through
    return shown


def _brought_about(
    before: Case[object], failed: Case[object], failed_at: int
) -> list[int]:
    """The positions of the calls in `failed` that failing the one at `failed_at`
    brought about: those `before`, the run it is planned from, did not make from
    the same lines of the code. The
    task that met the failure goes on in order; the others take turns with it
    that the failure changes, so theirs are only counted."""
    code = cache(_code_lines)

    def kinds(case: Case[object], *, same_task: bool) -> dict[int, tuple[object, ...]]:
        found: dict[int, tuple[object, ...]] = {}
        task = case.calls[failed_at]._task
        for at, call in enumerate(case.calls):
            if at <= failed_at or (call._task is task) is not same_task:
                continue
            found[at] = (*_key(call), *map(id, call._ways), code(call._lines))
        return found

    over: list[int] = []
    for same_task, unmatched in ((True, _left_over), (False, _more_of)):
        after = kinds(failed, same_task=same_task)
        expected = list(kinds(before, same_task=same_task).values())
        at = list(after)
        over += [at[one] for one in unmatched(expected, list(after.values()))]
    return sorted(over)


def _left_over[K: Hashable](expected: Sequence[K], after: Sequence[K]) -> list[int]:
    """The positions in `after` left over once as many as can be are matched,
    in order, with `expected`. Of two alike, the later is matched."""
    left, right = len(expected), len(after)
    while left and right and expected[left - 1] == after[right - 1]:
        left, right = left - 1, right - 1
    # Only calls that both made can be matched, so the others are left out of
    # the matching, which then takes time for the rest only.
    shared = set(expected[:left]) & set(after[:right])
    expected = [call for call in expected[:left] if call in shared]
    kept = [at for at in range(right) if after[at] in shared]
    over = set(range(right)) - set(kept)
    # How many can be matched of the first of each.
    most = [[0] * (len(kept) + 1)]
    for one in expected:
        above, row = most[-1], [0]
        for at, other in enumerate(kept):
            matched = one == after[other]
            row.append(above[at] + 1 if matched else max(above[at + 1], row[at]))
        most.append(row)
    left, right = len(expected), len(kept)
    while right:
        if left and expected[left - 1] == after[kept[right - 1]]:
            left, right = left - 1, right - 1
        elif left and most[left - 1][right] == most[left][right]:
            left -= 1
        else:
            right -= 1
            over.add(kept[right])
    return sorted(over)


def _more_of[K: Hashable](expected: Sequence[K], after: Sequence[K]) -> list[int]:
    """The positions in `after` of the calls there are more of than in
    `expected`. Of those alike, the earlier are left over. Their order does not
    count, as a failure changes the turns tasks take."""
    more = Counter(after)
    more.subtract(expected)
    over: list[int] = []
    for at, call in enumerate(after):
        if more[call] > 0:
            more[call] -= 1
            over.append(at)
    return over


def _run(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    before: Callable[[], object],
    real_threads: bool,
    case: Case[object],
    plan: _Plan | None,
    places: list[_Known],
) -> Case[object]:
    __tracebackhide__ = True
    case._boundaries = boundaries
    case._outsiders = _outsiders(boundaries)
    if plan is not None:
        case._planned = {
            at: _key(plan.from_run.calls[at])
            for start in case._starts
            for at in start.planned
        }
        case._planned_waits = plan.from_run._waits
    try:
        prepared = before()
    except BaseException as error:
        # The run has made no calls yet: it is named by those it is to fail.
        if plan is not None:
            case.calls = list(plan.from_run.calls)
        error.add_note(f"footfault: in `before`, ahead of the run with {case}")
        raise
    if inspect.iscoroutine(prepared):
        prepared.close()
        raise TypeError(
            "`before` gave a coroutine, which nothing runs. Make it a function"
            " that is not async, or do its work at the start of the target."
        )
    replaced = False
    paths = Paths((*_python(), "<"))
    try:
        with OURS, _replaced(boundaries, case, places):
            replaced = True
            if case._outside is not None:
                watch(case._outside)
            paths.watch()
            with THEIRS:
                result = target()
            if inspect.iscoroutine(result):
                _refuse_in_a_loop(result)
                with asyncio.Runner() as runner:
                    if not real_threads:
                        _take_turns(runner.get_loop())
                    with THEIRS:
                        result = runner.run(result)
            case.result = result
            if case._mistakes:
                raise case._mistakes[0]
    except (Exception, asyncio.CancelledError, SystemExit) as error:
        if not replaced:
            raise
        if case._mistakes and error is not case._mistakes[0]:
            _tell(case._mistakes[0], case)
            raise case._mistakes[0] from None
        differs = None if plan is None else plan.differs(case)
        if differs is not None:
            raise RunsDiffer(differs) from error
        _tell(error, case)
        raise
    except BaseException as error:
        # Stopped from outside, as by Ctrl-C or a time limit, or by a test's
        # own `pytest.fail`: wherever the run was, that is what to tell.
        _tell(error, case)
        raise
    finally:
        paths.unwatch()
        unwatch()
    case._paths = {path for path in paths.taken if _is_code(path[0])}
    differs = None if plan is None else plan.differs(case)
    if differs is not None:
        raise RunsDiffer(differs)
    return case


_P = ParamSpec("_P")
_T = TypeVar("_T")


def _take_turns(loop: asyncio.AbstractEventLoop) -> None:
    """Have the work handed to a thread run to its end before the loop goes on.

    The executor is made as the first work comes, as a loop that has one takes
    a thread of its own to shut it down, longer than most runs take."""
    hand, choose = loop.run_in_executor, loop.set_default_executor

    def set_default_executor(executor: Executor) -> None:
        del loop.run_in_executor, loop.set_default_executor
        choose(executor)

    def run_in_executor(
        executor: Executor | None, func: Callable[..., _T], *args: object
    ) -> asyncio.Future[_T]:
        if executor is None and "run_in_executor" in vars(loop):
            set_default_executor(_OneAtATime())
        return hand(executor, func, *args)

    try:
        loop.run_in_executor = run_in_executor
        loop.set_default_executor = set_default_executor
    except AttributeError:
        # A loop written in C, such as uvloop's, does not let them be replaced.
        choose(_OneAtATime())


class _OneAtATime(ThreadPoolExecutor):
    """Runs what is handed to a thread to its end before taking the next."""

    def __init__(self) -> None:
        super().__init__(max_workers=1)

    def submit(
        self, fn: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs
    ) -> Future[_T]:
        # The thread keeps what the work raises for whoever awaits it.
        future = super().submit(fn, *args, **kwargs)
        wait([future])
        return future


@dataclass(frozen=True)
class _Plan:
    """A run to make: it fails the calls of `starts`, the last of which is call
    `at` of the run `from_run`."""

    from_run: Case[object]
    at: int
    starts: list[_Start]
    # Whether it fails a call that no new path led to, and the plans to fail that
    # call in its other ways, for when this one takes a new path.
    probe: bool = False
    left: tuple[_Plan, ...] = ()

    @property
    def failure(self) -> Failure:
        """What call `at` fails with."""
        return next(start.failure for start in self.starts if self.at in start.planned)

    def differs(self, case: Case[object]) -> str | None:
        """Say how `case` strayed from the plan, up to the call it fails."""
        meant = f"the run meant to fail it with {self.failure}"
        for at, call in enumerate(self.from_run.calls[: self.at + 1]):
            if at == len(case.calls):
                said = f"{meant} ended after {at} calls"
            elif _key(case.calls[at]) != _key(call):
                made = case.calls[at]
                alike = _named_call(made) == _named_call(call)
                other = " another boundary named" if alike else ""
                said = f"to{other} {_named_call(made)} in {meant}"
            elif at == self.at and self.failure not in case.calls[at]._ways:
                said = (
                    "its arguments were others, for which the `when` of the failure"
                    f" does not hold, in {meant}"
                )
            else:
                continue
            return (
                f"Call #{at} was to {_named_call(call)} in the run with"
                f" {_named_run(self.from_run)},"
                f" but {said}. Each run must make the same calls in the same"
                " order up to the call it fails: forget in `before` what an"
                " earlier run left behind, and run work handed to threads one"
                " at a time."
            )
        return None


def _named_call(call: Call) -> str:
    """The call without its arguments, which runs are not compared by."""
    step = "" if call.step is None else f" step {call.step}"
    return f"{call.boundary}{step}"


def _key(call: Call) -> tuple[Boundary, int | None]:
    return (call.boundary, call.step)


@dataclass(frozen=True, eq=False)
class _Known:
    """A place that holds the call of a boundary."""

    boundary: Boundary
    owner: object
    name: str
    # Whether it is the one the boundary is named by.
    is_home: bool


def _find(boundaries: Sequence[Boundary]) -> list[_Known]:
    """Every place that holds a call of `boundaries`, which learn their names."""
    known: list[_Known] = []
    for boundary, held in zip(
        boundaries, holders([each.call for each in boundaries]), strict=True
    ):
        if not held:
            raise ValueError(
                f"footfault finds nothing that holds {boundary.call!r}, so it cannot"
                " replace it. Give the function or the method that the code under"
                " test calls, as an attribute of a module, a class, or an instance."
                " Where a class makes it anew each time, give what makes it, as"
                " `vars(Client)['send']` does."
            )
        home = vars(boundary).setdefault("_home", held[0])
        seen: set[tuple[int, str]] = set()
        for owner, name in (home, *held):
            if (id(owner), name) not in seen:
                known.append(_Known(boundary, owner, name, not seen))
                seen.add((id(owner), name))
    return known


@contextmanager
def _replaced(
    boundaries: Sequence[Boundary], case: Case[object], places: list[_Known]
) -> Generator[None]:
    """Replace the calls while the run goes. `places` is where they are held,
    found by the first run and kept for the others."""
    # What the owner holds itself is put back as it was held, so a
    # staticmethod stays one. A method found through an instance's class is
    # put back by removing the stand-in, so the instance is left as it was
    # rather than holding a bound method of its own.
    # Every call is looked up before any is replaced: an instance finds its
    # class's stand-in once that is in place, and one call would be recorded
    # by both.
    if not places:
        places += _find(boundaries)
    imported = set(sys.modules)
    made: set[int] = set()
    # Looking a call up can change its owner, as a cached property does, and
    # can fail, so each is set to be put back from then on.
    with ExitStack() as put_back:
        replacing: list[tuple[_Known, _Place, object]] = []
        stand_ins: dict[int, tuple[object, _Known]] = {}
        for known in places:
            place = _Place(known.owner, known.name)
            if not known.is_home and not place.holds(known.boundary.call):
                # The test has put something else there since it was found.
                continue
            put_back.callback(place.put_back)
            stand_in = _replacement(known, place, case, made)
            stand_ins[id(stand_in)] = stand_in, known
            replacing.append((known, place, stand_in))
        put_back.callback(_put_back_imported, imported, stand_ins, places)
        after = {known.boundary: known for known, *_ in replacing}
        taken: set[Boundary] = set()
        for known, place, stand_in in replacing:
            # A place that takes none is passed over where another does.
            last = known.boundary not in taken and known is after[known.boundary]
            with suppress(*() if last else (Exception,)):
                place.fill(stand_in)
                taken.add(known.boundary)
        yield


def _put_back_imported(
    imported: set[str],
    stand_ins: Mapping[int, tuple[object, _Known]],
    places: list[_Known],
) -> None:
    """Put back the calls in the modules the run was the first to import, which
    got the stand-ins of that run, and have later runs replace them there too."""
    for module in [sys.modules[name] for name in sys.modules.keys() - imported]:
        for name, held in list(_own(module).items()):
            stand_in, known = stand_ins.get(id(held), (None, None))
            if known is not None and held is stand_in:
                setattr(module, name, known.boundary.call)
                places.append(_Known(known.boundary, module, name, is_home=False))


class _Place:
    """Where a call is held, and what is to be there again after the run."""

    def __init__(self, owner: object, name: str) -> None:
        self._owner = owner
        self._name = name
        self._of_class = isinstance(owner, type)
        # Its class says where the owner holds it, as for a slot or a
        # property that can be set. Asked before any call is replaced.
        self._is_data = _is_data(type(owner), name)
        self._filled = False
        self._passed_on = False
        self._set: Callable[[object, str, object], None] = setattr
        self._found: object = _MISSING
        self._held = self._look()

    def _look(self) -> object:
        """What the owner holds itself, if anything."""
        if self._is_data:
            # Not by `getattr`, which can find a call made late in its place.
            kind = type(self._owner)
            held = inspect.getattr_static(kind, self._name)
            try:
                return type(held).__get__(held, self._owner, kind)
            except AttributeError:
                return _MISSING
        return _own(self._owner).get(self._name, _MISSING)

    def holds(self, call: object) -> bool:
        """Whether it is still there, as itself or as a class holds it."""
        held = self._gives() if self._held is _MISSING else self._held
        if isinstance(held, staticmethod | classmethod):
            held = held.__func__
        return is_same_call(held, call)

    def call(self) -> object:
        """The call as code gets it from the owner."""
        if self._is_data and self._held is not _MISSING:
            return self._held
        self._found = getattr(self._owner, self._name)
        return self._found

    def fill(self, stand_in: object) -> None:
        self._filled = True
        try:
            self._set(self._owner, self._name, stand_in)
        except BaseException as error:
            if self._takes_it_unasked(stand_in):
                return
            # An owner can refuse what it has been set to already.
            self._filled = self._look() is stand_in
            self._passed_on = not self._filled and self._gives() is stand_in
            if not (self._filled or self._passed_on):
                note = self._refused()
                if note:
                    error.add_note(note)
            raise
        # A proxy sets it on what it stands for, and some owners keep what
        # they are set to as an item.
        self._passed_on = not self._is_data and self._look() is not stand_in

    def _takes_it_unasked(self, stand_in: object) -> bool:
        """Put it in an instance that keeps a call of its own and lets no one set
        another, as one of a frozen dataclass."""
        if self._held is _MISSING or isinstance(self._owner, type | ModuleType):
            return False
        with suppress(AttributeError, TypeError):
            object.__setattr__(self._owner, self._name, stand_in)
        if self._look() is not stand_in:
            return False
        self._set = object.__setattr__
        return True

    def _refused(self) -> str:
        """What to name instead, for an owner that refused the stand-in."""
        kind = cast("type", self._owner) if self._of_class else type(self._owner)
        if is_fixed(kind):
            return (
                f"footfault: Python lets no one change {kind.__qualname__}, so"
                f" {self._name} cannot be replaced on it or its instances."
                " Have the code under test use a subclass made for the test and"
                " give the method of that, or replace a call the code reaches it"
                " through, such as what makes it."
            )
        if self._of_class:
            return ""
        return (
            f"footfault: {kind.__name__} instances do not take a stand-in for"
            f" {self._name}. Give `{kind.__name__}.{self._name}` instead."
        )

    def _gives(self) -> object:
        try:
            return getattr(self._owner, self._name)
        except _NOT_THERE:
            return _MISSING

    def put_back(self) -> None:
        if self._held is not _MISSING:
            if self._filled:
                self._set(self._owner, self._name, self._held)
        elif self._passed_on:
            self._put_back_beyond()
        elif self._of_class or self._is_data:
            # The code under test may have deleted the stand-in itself.
            if self._look() is not _MISSING:
                delattr(self._owner, self._name)
        else:
            # Not by `delattr`, which an owner such as a mock takes to mean
            # that it no longer has the call.
            cast("dict[str, object]", _own(self._owner)).pop(self._name, None)

    def _put_back_beyond(self) -> None:
        """Put back a call where only the owner knows it is held."""
        with suppress(AttributeError):
            delattr(self._owner, self._name)
        # Deleting is enough where the call was found through a class. Where
        # it was held itself, it is gone, or another shows from behind it.
        if not is_same_call(self._gives(), self._found):
            setattr(self._owner, self._name, self._found)


def _replacement(
    known: _Known,
    place: _Place,
    case: Case[object],
    made: set[int],
) -> object:
    """What to hold in place of the call: for a class, what binds as the call
    does; for any other owner, the stand-in itself. `made` gets the stand-ins
    of the run, by their id."""
    boundary, owner, name = known.boundary, known.owner, known.name
    if isinstance(owner, type) and not _is_data(type(owner), name):
        for of_metaclass, kind in ((False, owner), (True, type(owner))):
            for holder in kind.__mro__:
                if name in vars(holder):
                    held = vars(holder)[name]
                    bound = _BoundData if _takes_what_is_set(held) else _Bound
                    return bound(known, held, of_metaclass, case, made)
    original = _call(place.call())
    if bound_to(original) is not None:
        # A method stays one, though what it is bound to is not recorded.
        function = _stand_in(boundary, original, case, unrecorded=1)
        made.add(id(function))
        return MethodType(function, cast("MethodType", original).__self__)
    stand_in = _stand_in(boundary, original, case)
    made.add(id(stand_in))
    return stand_in


class _Bound:
    """
    Stands in for a call a class holds.

    The call is left to bind itself, whatever it is reached through, so what
    is got is bound, compares, and is called as the call it replaces.
    """

    def __init__(
        self,
        known: _Known,
        held: object,
        of_metaclass: bool,
        case: Case[object],
        made: set[int],
    ) -> None:
        self._boundary = known.boundary
        self._name = known.name
        self._held = held
        self._of_metaclass = of_metaclass
        self._case = case
        self._made = made
        # By the call and the instance it is got from, so that the same one is
        # got each time, as code that compares or looks up a call expects.
        self._stand_ins: dict[
            tuple[int, ...], tuple[object, Callable[..., object]]
        ] = {}

    @ours
    def __get__(self, instance: object, owner: type) -> object:
        held = self._held
        if self._of_metaclass:
            if instance is not None:
                # Only a class finds what its metaclass holds.
                name = self._name
                raise AttributeError(
                    f"{owner.__name__!r} object has no attribute {name!r}",
                    name=name,
                    obj=instance,
                )
            instance, owner = owner, type(owner)
        bind = getattr(type(held), "__get__", None)
        # What a property does to give the call is of the code.
        with THEIRS:
            given = held if bind is None else bind(held, instance, owner)
        if not callable(given):
            # A class gives a property itself, which is no call.
            return given
        function = given.__func__ if isinstance(given, MethodType) else given
        if id(function) in self._made:
            # An instance keeps a stand-in already: that of a boundary of its
            # own, or one the code got from another instance.
            return given
        # What the call is bound to is recorded, and given to an answer, as
        # the first of its arguments.
        if isinstance(given, MethodType) and (
            given.__self__ is instance or given.__self__ is owner
        ):
            return MethodType(self._standing_for(given.__func__), given.__self__)
        if isinstance(held, ClassMethodDescriptorType):
            return MethodType(self._standing_for(held, named_as=given), owner)
        # A builtin, a class, or an object that is called is bound to nothing,
        # as a static method is.
        if instance is None or bind is None or isinstance(held, staticmethod):
            return self._standing_for(given)
        if isinstance(held, MethodDescriptorType | WrapperDescriptorType):
            return MethodType(self._standing_for(held, named_as=given), instance)
        return self._standing_for(given, instance)

    def _standing_for(
        self, original: object, *bound_to: object, named_as: object = None
    ) -> Callable[..., object]:
        # A call written in C is named after the class it is got from.
        named_by = getattr(named_as, "__self__", None)
        key = (id(original), *map(id, bound_to), id(named_by))
        if key not in self._stand_ins:
            stand_in = _stand_in(
                self._boundary,
                _call(original),
                self._case,
                bound_to=bound_to,
                named_as=named_as,
            )
            # Kept with what it stands for, so that neither id is another's.
            self._stand_ins[key] = (original, stand_in)
            self._made.add(id(stand_in))
        return self._stand_ins[key][1]


class _BoundData(_Bound):
    """
    Stands in for a call that is given by what an instance keeps, as by a
    property or a slot.

    It is found before what the instance holds under its name, and what is
    set or deleted there goes where it would if it were not replaced.
    """

    def __set__(self, instance: object, value: object) -> None:
        if isinstance(self._held, cached_property):
            vars(instance)[self._name] = value
        else:
            cast("_Data", self._held).__set__(instance, value)

    def __delete__(self, instance: object) -> None:
        if not isinstance(self._held, cached_property):
            cast("_Data", self._held).__delete__(instance)
        elif self._name in vars(instance):
            del vars(instance)[self._name]
        else:
            raise AttributeError(self._name)


class _Data(Protocol):
    def __set__(self, instance: object, value: object) -> None: ...

    def __delete__(self, instance: object) -> None: ...


def _call(given: object) -> Callable[..., object]:
    return cast("Callable[..., object]", given)


def _is_data(owner: type, name: str) -> bool:
    """Whether instances of `owner` leave what `name` is to a descriptor."""
    return inspect.isdatadescriptor(inspect.getattr_static(owner, name, None))


def _takes_what_is_set(held: object) -> bool:
    # What a cached property gives is kept by the instance under its name,
    # where it would be found in place of the stand-in.
    return inspect.isdatadescriptor(held) or isinstance(held, cached_property)


def _own_text(thing: object, name: str) -> str | None:
    """The text `thing` has under `name`, such as its name, unless only code
    of its own would give one."""
    text = inspect.getattr_static(thing, name, None)
    if isinstance(text, GetSetDescriptorType):
        text = getattr(thing, name, None)
    return text if isinstance(text, str) else None


_MISSING = object()

# What reading an attribute that is not there raises. Objects that keep items as
# attributes often raise as for an item.
_NOT_THERE = (AttributeError, LookupError)


def _stand_in(
    boundary: Boundary,
    original: Callable[..., object],
    case: Case[object],
    *,
    bound_to: tuple[object, ...] = (),
    unrecorded: int = 0,
    named_as: object = None,
) -> Callable[..., object]:
    """
    A function to call in place of `original`.

    `bound_to` is recorded ahead of the arguments it is called with, and the
    first `unrecorded` of those are not; `original` gets neither.
    """
    reads_as: object = original
    signed_as = original
    if unrecorded and isinstance(original, MethodType):
        reads_as = signed_as = original.__func__
    elif unrecorded and isinstance(original, BuiltinMethodType | MethodWrapperType):
        # What a class holds, which takes what it is bound to as well.
        bound = original.__self__
        held_by = bound if isinstance(bound, type) else type(bound)
        signed_as = inspect.getattr_static(held_by, original.__name__, original)

    # What footfault calls itself as the run goes, as `len`.
    of_python = type(original) is BuiltinFunctionType and original.__self__ is builtins

    def is_ours() -> bool:
        """Whether the call is one that footfault, or a tool that follows the code
        as it runs, makes for itself."""
        caller = _getframe(2)
        return (
            WORKING.yes
            or (of_python and caller.f_code.co_filename == __file__)
            or _is_of_a_tool(caller)
        )

    def answer(*args: object, **kwargs: object) -> object:
        __tracebackhide__ = True
        if boundary.answer is not None and _called_within(case) is not boundary:
            try:
                return boundary.answer(*args, **kwargs)
            except TypeError as error:
                if not _takes(boundary.answer, args, kwargs):
                    error.add_note(_misfit(boundary))
                    case._mistakes.append(error)
                raise
        # The original has what it is bound to already.
        return original(*args[len(bound_to) :], **kwargs)

    def call(*args: object, **kwargs: object) -> object:
        __tracebackhide__ = True
        if is_ours():
            return original(*args[unrecorded:], **kwargs)
        args = (*bound_to, *args[unrecorded:])
        if _called_within(case) is not None:
            return answer(*args, **kwargs)
        at = _record(case, boundary, args, kwargs)
        failure = case.calls[at].failure
        if failure is None:
            given = answer(*args, **kwargs)
            if type(given) is AsyncGeneratorType and _taken_back(case, at):
                return streaming(lambda *_, **__: given)(*args, **kwargs)
            if _is_generator(given) and _taken_back(case, at):
                return iterating(lambda *_, **__: given)(*args, **kwargs)
            waits = _waits_for(given)
            if waits is not None:
                case._waits[at] = waits
            return given
        waits = _planned_wait(case, at)
        if waits is None:
            return _failed(case, failure, args, kwargs)
        case._waits[at] = waits

        def act() -> object:
            __tracebackhide__ = True
            return _failed(case, failure, args, kwargs)

        return _failing_later(waits, act)

    async def call_async(*args: object, **kwargs: object) -> object:
        __tracebackhide__ = True
        args = (*bound_to, *args[unrecorded:])
        if _called_within(case) is not None:
            return await _resolved(answer(*args, **kwargs))
        failure = case.calls[_record(case, boundary, args, kwargs)].failure
        if failure is None:
            return await _resolved(answer(*args, **kwargs))
        return await _resolved(_failed(case, failure, args, kwargs))

    def streaming(
        give: Callable[..., object], bound: tuple[object, ...] = (), skipped: int = 0
    ) -> Callable[..., AsyncGenerator[object, object]]:
        async def stream(
            *args: object, **kwargs: object
        ) -> AsyncGenerator[object, object]:
            __tracebackhide__ = True
            args = (*bound, *args[skipped:])
            recorded = _called_within(case) is None
            # The stream ends here, whether taken to its end, closed early, or
            # failed, and the answer ends with it, as the real stream would:
            # first the iterator it gave, then the answer itself where that is
            # another.
            async with AsyncExitStack() as closing:
                answered = give(*args, **kwargs)
                if not isinstance(answered, AsyncIterable):
                    raise TypeError(
                        f"The answer for the stream {boundary} is not async iterable"
                    )
                _close_with(closing, answered)
                items = aiter(answered)
                if items is not answered:
                    _close_with(closing, items)
                take = partial(anext, items)
                for step in itertools.count():
                    failure = None
                    if recorded:
                        at = _record(case, boundary, args, kwargs, step)
                        failure = case.calls[at].failure
                    item: object = None
                    # A failing step takes its item too, as one lost on the way.
                    try:
                        item = await take()
                    except StopAsyncIteration:
                        ended = True
                    else:
                        ended = False
                    if failure is not None:
                        try:
                            item = await _resolved(_failed(case, failure, args, kwargs))
                        except StopAsyncIteration:
                            # It fails by ending there, as one cut short does.
                            return
                    elif ended:
                        return
                    try:
                        sent = yield item
                    except Exception as thrown:
                        # What stops the code, such as a cancellation, is no step
                        # it takes: it closes the stream.
                        if ended or not isinstance(items, AsyncGenerator):
                            raise
                        take = partial(items.athrow, thrown)
                    else:
                        if isinstance(items, AsyncGenerator):
                            take = partial(items.asend, sent)
                    if ended:
                        return

        return stream

    def iterating(
        give: Callable[..., object], bound: tuple[object, ...] = (), skipped: int = 0
    ) -> Callable[..., Generator[object, object, object]]:
        def iterate(
            *args: object, **kwargs: object
        ) -> Generator[object, object, object]:
            __tracebackhide__ = True
            args = (*bound, *args[skipped:])
            recorded = _called_within(case) is None
            with ExitStack() as closing:
                answered = give(*args, **kwargs)
                if not isinstance(answered, Iterable):
                    raise TypeError(
                        f"The answer for the generator {boundary} is not iterable"
                    )
                items = iter(answered)
                if isinstance(items, Generator):
                    closing.callback(items.close)
                take = partial(next, items)
                for step in itertools.count():
                    failure = None
                    if recorded:
                        at = _record(case, boundary, args, kwargs, step)
                        failure = case.calls[at].failure
                    item: object = None
                    value: object = None
                    try:
                        item = take()
                    except StopIteration as end:
                        ended = True
                        value = end.value
                    else:
                        ended = False
                    if failure is not None:
                        try:
                            item = _failed(case, failure, args, kwargs)
                        except StopIteration as end:
                            return end.value
                    elif ended:
                        return value
                    try:
                        sent = yield item
                    except Exception as thrown:
                        if ended or not isinstance(items, Generator):
                            raise
                        take = partial(items.throw, thrown)
                    else:
                        if isinstance(items, Generator):
                            take = partial(items.send, sent)
                    if ended:
                        return value
            return None

        return iterate

    stream = streaming(answer, bound_to, unrecorded)
    iterate = iterating(answer, bound_to, unrecorded)

    # An object whose class makes calling it `async def` is not one itself,
    # so neither is its stand-in, which gives what calling the object would.
    def awaited_later(*args: object, **kwargs: object) -> object:
        return call_async(*args, **kwargs)

    def streamed_later(*args: object, **kwargs: object) -> object:
        return stream(*args, **kwargs)

    def iterated_later(*args: object, **kwargs: object) -> object:
        return iterate(*args, **kwargs)

    # What a partial calls is what it gives, so it is looked at instead.
    called = original
    while type(called) is partial:
        called = called.func
    calling = type(called).__call__
    if _says(inspect.isasyncgenfunction, original):
        stand_in: Callable[..., object] = stream
    elif inspect.isasyncgenfunction(calling):
        stand_in = streamed_later
    elif _says(inspect.iscoroutinefunction, original):
        stand_in = call_async
    elif inspect.iscoroutinefunction(calling):
        stand_in = awaited_later
    elif _says(inspect.isgeneratorfunction, original):
        stand_in = iterate
    elif inspect.isgeneratorfunction(calling):
        stand_in = iterated_later
    else:
        stand_in = call
    _read_as(stand_in, reads_as if named_as is None else named_as, signed_as)
    # An object that is called can have methods of its own, such as the
    # `cache_clear` of a cached function, that code calls on the stand-in.
    for name in _methods(original):
        setattr(stand_in, name, getattr(original, name))
    return stand_in


@ours
def _called_within(case: Case[object]) -> Boundary | None:
    """The boundary that makes the call being made, if one does: what it does to
    answer or to fail is outside the code, unlike what it calls back."""
    frame = _getframe(1)
    # Past those of the stand-in that asks.
    while frame is not None and _is_footfaults(frame):
        frame = frame.f_back
    if frame is not None and _is_code(frame.f_code.co_filename):
        if frame.f_code not in case._outsiders:
            return None
        frame = frame.f_back
    while frame is not None and frame.f_code is not _run.__code__:
        if _is_footfaults(frame):
            within = frame.f_locals.get("boundary")
            if isinstance(within, Boundary):
                return within
        elif _is_code(frame.f_code.co_filename):
            return None
        frame = frame.f_back
    return None


# The packages of the tools that Python calls at each line of the code: those that
# measure coverage, and debuggers.
_TOOLS = ("coverage", "bdb", "pdb", "pydevd", "_pydevd_bundle", "debugpy")


@ours
def _is_of_a_tool(frame: FrameType | None) -> bool:
    """Whether it is such a tool, rather than the code, that got to `frame`."""
    while frame is not None and not _is_code(frame.f_code.co_filename):
        module = frame.f_globals.get("__name__")
        if module is not None and module.partition(".")[0] in _TOOLS:
            return True
        if _is_footfaults(frame):
            return False
        frame = frame.f_back
    return False


def _is_footfaults(frame: FrameType) -> bool:
    return frame.f_globals.get("__package__") == __package__


def _outsiders(boundaries: Sequence[Boundary]) -> set[CodeType]:
    """The code of the calls, and of what the test gives to answer or fail them."""
    return {
        code
        for boundary in boundaries
        for given in (
            boundary.call,
            boundary.answer,
            *(failure.act for failure in boundary.failures),
        )
        for code in _codes(given)
    }


def _codes(given: object) -> Iterator[CodeType]:
    """The code that runs as `given` is called, within what wraps it too."""
    while given is not None:
        if type(given) is partial:
            given = given.func
        elif type(given) is MethodType:
            given = given.__func__
        elif isinstance(given, _Raises | _Builds):
            given = given.make
        elif type(given) is FunctionType:
            yield given.__code__
            given = vars(given).get("__wrapped__")
        else:
            call = inspect.getattr_static(type(given), "__call__", None)
            given = call if isinstance(call, FunctionType) else None


def _failed(
    case: Case[object],
    failure: Failure,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> object:
    """What a call gives as it fails."""
    __tracebackhide__ = True
    try:
        return failure.act(*args, **kwargs)
    except Exception as error:
        if isinstance(failure.act, _Builds):
            error.add_note(
                f"footfault: raised by the `make` of `returns` for {str(failure)!r},"
                " which is to build what the call returns. For a call that raises,"
                " use `raises`."
            )
            case._mistakes.append(error)
        raise


def _takes(
    call: Callable[..., object], args: tuple[object, ...], kwargs: dict[str, object]
) -> bool:
    """Whether `call` can be called with the arguments, as far as it says."""
    try:
        signature = inspect.signature(call)
    except (TypeError, ValueError):
        return True
    try:
        signature.bind(*args, **kwargs)
    except TypeError:
        return False
    return True


def _misfit(boundary: Boundary) -> str:
    said = (
        f"footfault: the answer of {boundary} does not take the arguments the call"
        " was made with."
    )
    if isinstance(boundary._home[0], type):
        said += (
            " For a method of a class, they start with the instance, or with the"
            " class for a class method."
        )
    return said


def _says(kind: Callable[[object], bool], call: object) -> bool:
    # Asking reads attributes that calling does not, which an object that
    # makes up its attributes can fail to give.
    with suppress(*_NOT_THERE):
        return kind(call)
    return False


def _read_as(stand_in: Callable[..., object], call: object, signed_as: object) -> None:
    """Have code that reads the name or signature of a stand-in find those
    of the call, and the signature of `signed_as`. Unlike `functools.wraps`,
    this gives up what the call cannot give, or gives that is no name."""
    stand_in.__annotations__ = {}
    vars(stand_in).update(_own(call))
    for name in WRAPPER_ASSIGNMENTS:
        try:
            given = getattr(call, name)
        except _NOT_THERE:
            continue
        if type(call) in _WRITTEN_AS_ONE or isinstance(given, str):
            setattr(stand_in, name, given)
    if type(call) is BuiltinFunctionType:
        # Bound to its module, or to nothing, which binds no stand-in.
        vars(stand_in)["__self__"] = call.__self__
    vars(stand_in)["__wrapped__"] = signed_as


def _methods(call: object) -> Iterator[str]:
    """The public methods `call` has, as its class says, not as `dir` does,
    which can run code of its own."""
    holders = call.__mro__ if isinstance(call, type) else type(call).__mro__
    for name in {name: None for holder in holders for name in vars(holder)}:
        if not name.startswith("_") and isinstance(
            inspect.getattr_static(call, name, None), _METHODS
        ):
            yield name


# What Python itself gives a name and a signature.
_WRITTEN_AS_ONE = (
    FunctionType,
    BuiltinFunctionType,
    MethodType,
    MethodDescriptorType,
    ClassMethodDescriptorType,
    WrapperDescriptorType,
)

_METHODS = (
    FunctionType,
    MethodDescriptorType,
    classmethod,
    staticmethod,
    ClassMethodDescriptorType,
)


@ours
def _close_with(closing: AsyncExitStack, opened: object) -> None:
    close = getattr(opened, "aclose", None)
    if close is not None:
        closing.push_async_callback(close)


@contextmanager
def _sync_context() -> Generator[None]:
    yield


@asynccontextmanager
async def _async_context() -> AsyncGenerator[None]:
    yield


# What a function under `contextmanager` gives runs nothing until it is entered.
_CONTEXT = type(_sync_context())
_ASYNC_CONTEXT = type(_async_context())


@ours
def _is_generator(given: object) -> bool:
    # A generator can also be a coroutine of the old kind, which is awaited.
    return inspect.isgenerator(given) and not inspect.isawaitable(given)


@ours
def _waits_for(given: object) -> _Wait | None:
    """How code waits for `given`, if that leaves all its work until then, as
    a future, say, does not."""
    if type(given) is _CONTEXT:
        return "enter"
    if type(given) is _ASYNC_CONTEXT:
        return "enter async"
    if not isinstance(given, Coroutine):
        return None
    return "either" if isinstance(given, AbstractAsyncContextManager) else "await"


def _failing_later(waits: _Wait, act: Callable[[], object]) -> object:
    """What fails with `act` once the code waits for it."""
    if waits == "enter":
        return _Entered(act)
    if waits == "enter async":
        return _EnteredAsync(act)
    failing = _awaited(act)
    return _Either(act, failing) if waits == "either" else failing


async def _awaited(act: Callable[[], object]) -> object:
    __tracebackhide__ = True
    return await _resolved(act())


class _Entered:
    """Fails as it is entered. Where the failure gives something to enter in
    its place, that is entered."""

    def __init__(self, act: Callable[[], object]) -> None:
        self._act = act
        self._within = ExitStack[bool | None]()

    def __enter__(self) -> object:
        __tracebackhide__ = True
        instead = self._act()
        if isinstance(instead, AbstractContextManager):
            return self._within.enter_context(instead)
        return instead

    def __exit__(
        self,
        kind: type[BaseException] | None,
        raised: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        return self._within.__exit__(kind, raised, traceback)


class _EnteredAsync:
    """What `_Entered` is, for `async with`."""

    def __init__(self, act: Callable[[], object]) -> None:
        self._act = act
        self._within = AsyncExitStack[bool | None]()

    async def __aenter__(self) -> object:
        __tracebackhide__ = True
        instead = await _resolved(self._act())
        if isinstance(instead, AbstractAsyncContextManager):
            return await self._within.enter_async_context(instead)
        return instead

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        raised: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        return await self._within.__aexit__(kind, raised, traceback)


class _Either(_EnteredAsync, Coroutine[object, object, object]):
    """Fails as it is awaited or entered, as code can do either with a request
    of aiohttp. `failing` is what to await."""

    def __init__(
        self, act: Callable[[], object], failing: Coroutine[object, object, object]
    ) -> None:
        super().__init__(act)
        self._failing = failing

    async def __aenter__(self) -> object:
        __tracebackhide__ = True
        self.close()
        return await super().__aenter__()

    def send(self, value: object, /) -> object:
        return self._failing.send(value)

    def throw(
        self,
        typ: type[BaseException] | BaseException,
        val: object = None,
        tb: TracebackType | None = None,
    ) -> object:
        raised = val if isinstance(val, BaseException) else typ
        if isinstance(raised, type):
            raised = raised()
        return self._failing.throw(raised)

    def close(self) -> None:
        self._failing.close()

    def __await__(self) -> Generator[object, object, object]:
        return self._failing.__await__()


@ours
def _taken_back(case: Case[object], at: int) -> bool:
    """Take back the call recorded at `at`, which gave a stream, so that the
    steps of the stream are what can fail. One that made calls of its own
    did more than give the stream, and stays."""
    with _RECORDING:
        if at != len(case.calls) - 1:
            return False
        case.calls.pop()
    return True


@ours
def _planned_wait(case: Case[object], at: int) -> _Wait | None:
    """How code waits for what the call at `at`, which met a failure, gives,
    from the run this one is planned from. A later try fails as the first did."""
    for began in sorted(case._planned, reverse=True):
        if (
            began in case._planned_waits
            and began <= at
            and case.calls[began].boundary is case.calls[at].boundary
        ):
            return case._planned_waits[began]
    return None


def _leading_here() -> list[_Line]:
    """The lines of the run that led to the call being recorded, the nearest
    first. Which of them to show is settled after the run, as finding that out
    makes calls that the run may have replaced."""
    lines: list[_Line] = []
    frame: FrameType | None = _getframe()
    # Past the run is the test, which leads to every call.
    while frame is not None and frame.f_code is not _run.__code__:
        code = frame.f_code
        lines.append((code.co_filename, frame.f_lineno, code.co_name))
        frame = frame.f_back
    return lines


@ours
def _record(
    case: Case[object],
    boundary: Boundary,
    args: tuple[object, ...],
    kwargs: dict[str, object],
    step: int | None = None,
) -> int:
    """Record a call with the failure it meets, if it is one to fail, and
    give its position."""
    __tracebackhide__ = True
    ways = _ways(case, boundary, args, kwargs)
    task = None
    lines = tuple(_leading_here())
    lines = case._alike.setdefault(lines, lines)
    with suppress(RuntimeError):
        # Kept, a task would keep open what it left open.
        current = asyncio.current_task()
        task = None if current is None else ref(current)
    made = Call(boundary, args, kwargs, step, None, ways, lines, task)
    # Asked before the lock is taken, as it compares what the test gave.
    tries = [start for start in case._starts if _is_try(case, start, made)]
    # Calls made from threads at once still each take their own position.
    with _RECORDING:
        failure = _meets(case, made, tries)
        case.calls.append(replace(made, failure=failure))
        at = len(case.calls) - 1
        if failure is not None:
            case._led_to[at] = list(lines)
        return at


_RECORDING = threading.Lock()
_RUNNING = threading.Lock()


def _ways(
    case: Case[object],
    boundary: Boundary,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> Sequence[Failure]:
    """The failures of `boundary` a call with the arguments can meet, asked as it
    is made: the code can change what it gave later."""
    __tracebackhide__ = True
    if not boundary._chooses:
        return boundary.failures
    try:
        return [
            failure
            for failure in boundary.failures
            if failure.when is None or failure.when(*args, **kwargs)
        ]
    except Exception as error:
        error.add_note(
            f"footfault: raised by the `when` of a failure of {boundary}, which is"
            " called with the arguments of each call to it."
        )
        case._mistakes.append(error)
        raise


def _is_try(case: Case[object], start: _Start, call: Call) -> bool:
    """Whether `call` tries again the one `start` fails on every try, or is one
    of the calls it fails all of."""
    if start.at >= len(case.calls):
        return False
    first = case.calls[start.at]
    if start.every:
        return _key(call) == _key(first)
    tries = start.tries
    if tries is None:
        return False
    # Whose a file is was found out before the run, for every file that led to
    # the tries: finding it out makes calls that the run may have replaced.
    files = {file for file, _, _ in tries.lines}
    return (
        _key(call) == _key(first)
        and (
            _given(call) == _given(first)
            if tries.alike
            else tuple(line for line in call._lines if line[0] in files) == tries.lines
        )
        and all(
            nth < len(call.args)
            and nth < len(first.args)
            and _equal(first.args[nth], call.args[nth])
            for nth in tries.args
        )
        and all(
            name in call.kwargs
            and name in first.kwargs
            and _equal(first.kwargs[name], call.kwargs[name])
            for name in tries.kwargs
        )
    )


def _meets(case: Case[object], call: Call, tries: Sequence[_Start]) -> Failure | None:
    """The failure `call`, the next of `case`, meets. It is one of the `tries` of
    the calls that fail on every try, or that fail with every other."""
    at = len(case.calls)
    for start in case._starts:
        if start.failure not in call._ways:
            continue
        if at in start.planned:
            if case._planned[at] != _key(call):
                continue
        elif start not in tries or (start.tries and at < start.tries.at):
            continue
        elif case._tried[start.at] >= start.most:
            if start.at not in case._let_through:
                case._let_through.append(start.at)
            continue
        case._tried[start.at] += 1
        return start.failure
    return None


async def _resolved(value: object) -> object:
    __tracebackhide__ = True
    with OURS:
        waits = inspect.isawaitable(value)
    return await value if waits else value
