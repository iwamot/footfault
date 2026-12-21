"""Runs of code with one of its outside calls failing at a time."""

from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
    Iterator,
    Sequence,
)
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import AsyncExitStack, ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from functools import wraps
from types import ClassMethodDescriptorType
from typing import Generic, Literal, ParamSpec, TypeVar, cast, overload

_R = TypeVar("_R")


@dataclass(frozen=True)
class Failure:
    """
    One way a call fails: `act` stands in for the call when it fails.

    A lasting failure fails, from the call it fails on, every later call to
    the same boundary in the same way, as a service that has gone away does.
    An answered failure lets the call be answered before `act` stands in
    for what it gives back, as when a service does what it was asked and
    its answer is lost on the way back.
    """

    label: str
    act: Callable[..., object]
    lasting: bool = False
    answered: bool = False


def _named(label: str, answered: bool) -> str:
    return f"{label} after answering" if answered else label


def raises(
    make: Callable[[], BaseException],
    *,
    lasting: bool = False,
    answered: bool = False,
) -> Failure:
    """
    A failure that raises the exception `make` builds.

    Args:
        make (Callable[[], BaseException]): Builds a fresh exception each
            time the call fails.
        lasting (bool): Fail every later call to the boundary as well.
        answered (bool): Answer the call first, then raise in place of
            what it gives back. An answer that raises raises that instead.

    Returns:
        Failure: The failure, labelled with the exception's repr.
    """

    def act(*_: object, **__: object) -> object:
        raise make()

    return Failure(_named(repr(make()), answered), act, lasting, answered)


def returns(
    label: str,
    make: Callable[[], object],
    *,
    lasting: bool = False,
    answered: bool = False,
) -> Failure:
    """
    A failure the call reports in what it returns, such as an exit code.

    Args:
        label (str): How the failure is named in a case.
        make (Callable[[], object]): Builds what the call returns when it
            fails, or what a stream gives in place of its item.
        lasting (bool): Fail every later call to the boundary as well.
        answered (bool): Answer the call first, then return what `make`
            builds in place of what it gives back. An answer that raises
            raises that instead.

    Returns:
        Failure: The failure.
    """
    return Failure(
        _named(label, answered),
        lambda *_, **__: make(),
        lasting,
        answered,
    )


# Compared by identity: two boundaries alike are still two places.
@dataclass(frozen=True, eq=False)
class Boundary:
    """
    Where code reaches the outside world, and how that call is answered.

    While a run goes, `owner.name` is replaced by a stand-in that records
    each call and answers it with `answer`, unless it is the call that run
    fails, which `failures` answers instead. Without `answer`, the call is
    answered by what the stand-in replaced, such as a fake's own method or
    a real part that runs in the test. The owner can be a module, a class,
    or an instance.

    A boundary that is an `async def` gets a stand-in that is one too, and
    `answer` or a failure may give a plain value or an awaitable. A boundary
    that is an async generator function is a stream: `answer` gives an
    async iterable, and each item taken from the stream, as well as the
    step that finds it has ended, counts as a call of its own. Closing the
    stream closes the answer, as does a failure that raises.
    """

    owner: object
    name: str
    answer: Callable[..., object] | None = None
    failures: Sequence[Failure] = ()

    def __str__(self) -> str:
        owner = getattr(self.owner, "__name__", type(self.owner).__name__)
        return f"{owner}.{self.name}"


@dataclass(frozen=True)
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

    def __str__(self) -> str:
        step = "" if self.step is None else f" step {self.step}"
        return f"{self.boundary}{step}"


@dataclass
class Case(Generic[_R]):
    """
    One run: the calls it made, which failed and how, and its result.

    A run's failures start at no more than two calls: the one at
    `failed_at`, and, among the calls only that failure brought about, the
    one at `then_at`. A lasting failure goes on to the later calls to its
    boundary.
    """

    failed_at: int | None = None
    failure: Failure | None = None
    calls: list[Call] = field(default_factory=list)
    # What the target returned, once its run has ended; a case is yielded only
    # then.
    result: _R = field(default_factory=lambda: cast("_R", None))
    then_at: int | None = None
    then_failure: Failure | None = None
    # The call the run it is planned from made at each position it fails, so
    # a run that makes another call there does not fail that one.
    _planned: dict[int, tuple[Boundary, int | None]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @property
    def failed_call(self) -> Call | None:
        """The call this run failed first; None for the run with none failing."""
        return None if self.failed_at is None else self.calls[self.failed_at]

    @property
    def then_call(self) -> Call | None:
        """The call this run failed second; None for a run failing one call."""
        return None if self.then_at is None else self.calls[self.then_at]

    @property
    def failed_calls(self) -> list[Call]:
        """Every call that met a failure, in the order made: those this run
        failed first and second, and those a lasting failure went on to."""
        return [call for call in self.calls if call.failure is not None]

    def __str__(self) -> str:
        if self.failed_at is None or self.failure is None:
            return "no call failing"
        said = _failing(self.failed_at, self.calls[self.failed_at], self.failure)
        if self.then_at is None or self.then_failure is None:
            return said
        then = _failing(self.then_at, self.calls[self.then_at], self.then_failure)
        return f"{said}, then {then}"

    # pytest shows an assertion message that is not a string by its repr,
    # so a case passed as one names its run only if its repr does.
    __repr__ = __str__


def _failing(at: int, call: Call, failure: Failure) -> str:
    lasting = " from then on" if failure.lasting else ""
    return f"call #{at} to {call} failing with {failure.label}{lasting}"


class RunsDiffer(Exception):
    """
    A run made other calls than the run it was planned from.

    A run fails a call by its position, so it fails the call meant only if,
    up to that position, it makes the same calls in the same order as the
    run the position was taken from: the run with no call failing, or for a
    second failure, the run failing the first call.
    """


class NoBoundaryCalled(Exception):
    """
    The run with no call failing called none of the boundaries that can fail.

    It leaves no call to fail, so the runs would test nothing. A boundary
    replaces the call on the owner it names, and code that looks the call
    up somewhere else, such as on the module it imported the call into,
    goes past it.
    """


@overload
def cases(
    target: Callable[[], Coroutine[object, object, _R]],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = ...,
    second_failures: bool | Literal["all"] = ...,
    real_threads: bool = ...,
) -> Iterator[Case[_R]]: ...


@overload
def cases(
    target: Callable[[], _R],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = ...,
    second_failures: bool | Literal["all"] = ...,
    real_threads: bool = ...,
) -> Iterator[Case[_R]]: ...


def cases(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = lambda: None,
    second_failures: bool | Literal["all"] = False,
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
    given. What it raises comes
    out where it is awaited, as from a thread.

    With `second_failures`, each case failing one call is followed by one
    case per call that failure brought about and way that call can fail,
    failing it as well: such as a retry, a resend, or a note saying the
    first call failed. A call is brought about by the failure when it is
    left over once the calls after the failure are matched, in order and
    from the end, with the calls the run with none failing made after the
    same point: what a run does to recover comes between, and what it does
    after carries on as before. Calls are matched by their boundary, not
    their arguments, so a call to recover that takes the place of a call to
    the same boundary is not one the failure brought about. With
    `second_failures="all"`, every call the run made after the failed one
    is failed as well in turn, whether the failure brought it about or not,
    such as a second store searched after the first failed.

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
            what an earlier run left behind, such as a cache. Its calls go to
            the real boundaries: they are not the run's, and none fails.
        second_failures (bool | Literal["all"]): Also fail, once more,
            each call a failure brought about; with "all", each call after
            the failed one.
        real_threads (bool): Run work a coroutine hands to a thread
            alongside the loop, for code that waits on the loop meanwhile.

    Returns:
        Iterator[Case]: The runs, the one with no call failing first.

    Raises:
        RunsDiffer: A run made other calls, up to the one it was to fail,
            than the run it was planned from.
        NoBoundaryCalled: The run with no call failing called none of the
            boundaries, or none of those that list failures.
        ValueError: Two boundaries name the same call, before anything
            runs.
        TypeError: `before` gave a coroutine, before the target runs.
        RuntimeError: A run starts while another is going on in the
            process, before it replaces any call.
        Exception: An exception that escapes `target`, with a note naming
            the case it escaped from.
    """

    seen: set[tuple[int, str]] = set()
    for boundary in boundaries:
        # The later of two would replace the earlier, which no run would
        # call or fail.
        where = (id(boundary.owner), boundary.name)
        if where in seen:
            raise ValueError(f"{boundary} is given as a boundary more than once.")
        seen.add(where)

    def run(case: Case[object], plan: _Plan | None = None) -> Case[object]:
        # Runs that overlap would replace the same calls and put back each
        # other's stand-ins, so one is refused rather than waited for.
        if not _RUNNING.acquire(blocking=False):
            raise RuntimeError(
                "Another run of `cases` is going on in this process. Runs"
                " replace calls every part of the process sees, so they go"
                " one at a time."
            )
        try:
            return _run(target, boundaries, before, real_threads, case, plan)
        finally:
            _RUNNING.release()

    happy = run(Case())
    # Boundaries that only answer are left out when some list failures.
    failing = [boundary for boundary in boundaries if boundary.failures]
    looked_for = failing or list(boundaries)
    called = {call.boundary for call in happy.calls}
    if not called & set(looked_for):
        missed = looked_for if happy.calls else boundaries
        names = ", ".join(str(boundary) for boundary in missed)
        raise NoBoundaryCalled(
            f"The run with no call failing called none of {names}."
            " Name each boundary's owner as the code under test looks the"
            " call up: a function imported with `from module import name`"
            " is looked up on the importing module."
        )
    yield _shown(happy)
    for position, call in enumerate(happy.calls):
        for failure in call.boundary.failures:
            first = run(Case(position, failure), _Plan(happy, position, failure))
            yield _shown(first)
            if not second_failures:
                continue
            after = (
                range(position + 1, len(first.calls))
                if second_failures == "all"
                else _brought_about(happy, first, position)
            )
            for then_at in after:
                then_boundary = first.calls[then_at].boundary
                if failure.lasting and then_boundary is call.boundary:
                    # It fails already, as every later call to it does.
                    continue
                for then_failure in then_boundary.failures:
                    yield _shown(
                        run(
                            Case(
                                position,
                                failure,
                                then_at=then_at,
                                then_failure=then_failure,
                            ),
                            _Plan(first, then_at, then_failure),
                        )
                    )


def _shown(case: Case[_R]) -> Case[_R]:
    """A copy of `case` to yield, so that what is done to it leaves the runs
    still to come as they were planned."""
    return replace(case, calls=list(case.calls))


def _brought_about(
    happy: Case[object], failed: Case[object], failed_at: int
) -> list[int]:
    """The positions of the calls in `failed` its failure brought about."""
    start = failed_at + 1
    # Reversed, so that of two alike calls the later one is matched.
    after = [_key(c) for c in reversed(failed.calls[start:])]
    expected = [_key(c) for c in reversed(happy.calls[start:])]
    matched = SequenceMatcher(None, expected, after, autojunk=False)
    last = len(failed.calls) - 1
    shared = {
        last - (block.b + offset)
        for block in matched.get_matching_blocks()
        for offset in range(block.size)
    }
    return [at for at in range(start, len(failed.calls)) if at not in shared]


def _run(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    before: Callable[[], object],
    real_threads: bool,
    case: Case[object],
    plan: _Plan | None,
) -> Case[object]:
    if plan is not None:
        case._planned = {
            at: _key(plan.from_run.calls[at])
            for at in (case.failed_at, case.then_at)
            if at is not None
        }
    prepared = before()
    if inspect.iscoroutine(prepared):
        prepared.close()
        raise TypeError(
            "`before` gave a coroutine, which nothing runs. Make it a function"
            " that is not async, or do its work at the start of the target."
        )
    with _replaced(boundaries, case):
        try:
            result = target()
            if inspect.iscoroutine(result):
                with asyncio.Runner() as runner:
                    if not real_threads:
                        runner.get_loop().set_default_executor(_OneAtATime())
                    result = runner.run(result)
            case.result = result
        except Exception as error:
            differs = None if plan is None else plan.differs(case)
            if differs is not None:
                raise RunsDiffer(differs) from error
            error.add_note(f"footfault: {case}")
            raise
    differs = None if plan is None else plan.differs(case)
    if differs is not None:
        raise RunsDiffer(differs)
    return case


_P = ParamSpec("_P")
_T = TypeVar("_T")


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
    """A run to make: `failure` fails call `at` of the run `from_run`."""

    from_run: Case[object]
    at: int
    failure: Failure

    def differs(self, case: Case[object]) -> str | None:
        """Say how `case` strayed from the plan, up to the call it fails."""
        meant = f"the run meant to fail it with {self.failure.label}"
        for at, call in enumerate(self.from_run.calls[: self.at + 1]):
            if at == len(case.calls):
                said = f"{meant} ended after {at} calls"
            elif _key(case.calls[at]) != _key(call):
                said = f"to {case.calls[at]} in {meant}"
            else:
                continue
            return (
                f"Call #{at} was to {call} in the run with {self.from_run},"
                f" but {said}. Each run must make the same calls in the same"
                " order up to the call it fails: forget in `before` what an"
                " earlier run left behind, and run work handed to threads one"
                " at a time."
            )
        return None


def _key(call: Call) -> tuple[Boundary, int | None]:
    return (call.boundary, call.step)


@contextmanager
def _replaced(boundaries: Sequence[Boundary], case: Case[object]) -> Generator[None]:
    # What the owner holds itself is put back as it was held, so a
    # staticmethod stays one. A method found through an instance's class is
    # put back by removing the stand-in, so the instance is left as it was
    # rather than holding a bound method of its own.
    # Every call is looked up before any is replaced: an instance finds its
    # class's stand-in once that is in place, and one call would be recorded
    # by both.
    replacing = [
        (
            boundary,
            _held(boundary.owner, boundary.name),
            _bound_stand_in(boundary, case),
        )
        for boundary in boundaries
    ]
    # Each boundary is set to be put back as soon as it is replaced, so one
    # that cannot be replaced still leaves those before it as they were.
    with ExitStack() as put_back:
        for boundary, held, stand_in in replacing:
            try:
                setattr(boundary.owner, boundary.name, stand_in)
            except BaseException:
                # A property can refuse what it has been set to already.
                if _held(boundary.owner, boundary.name) is stand_in:
                    _put_back(boundary, held)
                raise
            put_back.callback(_put_back, boundary, held)
        yield


def _bound_stand_in(boundary: Boundary, case: Case[object]) -> object:
    """The stand-in, reached through its owner as the call it replaces is."""
    owner, name = boundary.owner, boundary.name
    if isinstance(owner, type):
        for holder in owner.__mro__:
            if name in vars(holder):
                return _Bound(boundary, vars(holder)[name], case)
    # What an instance gives is bound already, as is what a class finds in its
    # metaclass.
    return _stand_in(boundary, getattr(owner, name), case)


class _Bound:
    """
    Stands in for a call a class holds.

    The call is left to bind itself, whatever it is reached through, so it
    is called just as it would be if it were not replaced.
    """

    def __init__(self, boundary: Boundary, held: object, case: Case[object]) -> None:
        self._boundary = boundary
        self._held = held
        self._case = case

    def __get__(self, instance: object, owner: type) -> Callable[..., object]:
        held = self._held
        bind = getattr(type(held), "__get__", None)
        original = held if bind is None else bind(held, instance, owner)
        # What the call is bound to is recorded, and given to an answer, as
        # the first of its arguments. A builtin, a class, or an object that
        # is called is bound to nothing, as a static method is.
        if isinstance(held, classmethod | ClassMethodDescriptorType):
            bound_to: tuple[object, ...] = (owner,)
        elif instance is None or bind is None or isinstance(held, staticmethod):
            bound_to = ()
        else:
            bound_to = (instance,)
        return _stand_in(
            self._boundary, cast(Callable[..., object], original), self._case, bound_to
        )


def _held(owner: object, name: str) -> object:
    """What `owner` holds itself under `name`: in its dict, or where its class
    says, as for a slot or a property that can be set."""
    if name in getattr(owner, "__dict__", {}):
        return vars(owner)[name]
    if inspect.isdatadescriptor(inspect.getattr_static(type(owner), name, None)):
        return getattr(owner, name, _NOT_OWN)
    return _NOT_OWN


def _put_back(boundary: Boundary, held: object) -> None:
    if held is _NOT_OWN:
        delattr(boundary.owner, boundary.name)
    else:
        setattr(boundary.owner, boundary.name, held)


_NOT_OWN = object()


def _stand_in(
    boundary: Boundary,
    original: Callable[..., object],
    case: Case[object],
    bound_to: tuple[object, ...] = (),
) -> Callable[..., object]:
    def answer(*args: object, **kwargs: object) -> object:
        if boundary.answer is not None:
            return boundary.answer(*args, **kwargs)
        # The original has what it is bound to already.
        return original(*args[len(bound_to) :], **kwargs)

    if inspect.isasyncgenfunction(original):

        @wraps(original)
        def stream(*args: object, **kwargs: object) -> AsyncIterator[object]:
            return _stream(boundary, answer, case, (*bound_to, *args), kwargs)

        return stream

    # Code that reads a call's name or signature finds those of the call.
    @wraps(original)
    def call(*args: object, **kwargs: object) -> object:
        args = (*bound_to, *args)
        failure = _record(case, Call(boundary, args, kwargs))
        if failure is None:
            return answer(*args, **kwargs)
        if failure.answered:
            given = answer(*args, **kwargs)
            if inspect.isawaitable(given):
                return _then(given, failure, args, kwargs)
        return failure.act(*args, **kwargs)

    # An object whose class makes calling it `async def` fails where it is
    # awaited, as a function does.
    if not any(
        inspect.iscoroutinefunction(called)
        for called in (original, type(original).__call__)
    ):
        return call

    @wraps(original)
    async def call_async(*args: object, **kwargs: object) -> object:
        return await _resolved(call(*args, **kwargs))

    return call_async


async def _then(
    given: Awaitable[object],
    failure: Failure,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> object:
    """Wait for the answer to be given, then fail in its place."""
    await given
    return await _resolved(failure.act(*args, **kwargs))


async def _stream(
    boundary: Boundary,
    answer: Callable[..., object],
    case: Case[object],
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> AsyncIterator[object]:
    answered = answer(*args, **kwargs)
    if not isinstance(answered, AsyncIterable):
        raise TypeError(f"The answer for the stream {boundary} is not async iterable")
    items = aiter(answered)
    # The stream ends here, whether taken to its end, closed early, or failed,
    # and the answer ends with it, as the real stream would: first the
    # iterator it gave, then the answer itself where that is another object.
    async with AsyncExitStack() as closing:
        for opened in (items,) if items is answered else (answered, items):
            close = getattr(opened, "aclose", None)
            if close is not None:
                closing.push_async_callback(close)
        step = 0
        while True:
            failure = _record(case, Call(boundary, args, kwargs, step))
            step += 1
            # A failing step takes its item too, as one lost on the way.
            try:
                item = await anext(items)
            except StopAsyncIteration:
                ended = True
            else:
                ended = False
            if failure is not None:
                yield await _resolved(failure.act(*args, **kwargs))
            elif not ended:
                yield item
            if ended:
                return


def _record(case: Case[object], call: Call) -> Failure | None:
    """Record a call with the failure it meets, if it is one to fail, and
    give that failure."""
    # Calls made from threads at once still each take their own position.
    with _RECORDING:
        failure = _meets(case, call)
        case.calls.append(replace(call, failure=failure))
    return failure


_RECORDING = threading.Lock()
_RUNNING = threading.Lock()


def _meets(case: Case[object], call: Call) -> Failure | None:
    """The failure the next call of `case`, `call`, meets, if any."""
    at = len(case.calls)
    for failed_at, failure in (
        (case.failed_at, case.failure),
        (case.then_at, case.then_failure),
    ):
        if failed_at is None or failure is None:
            continue
        if at == failed_at:
            if case._planned[at] == _key(call):
                return failure
        elif (
            failure.lasting
            and at > failed_at
            and case.calls[failed_at].failure is failure
            and call.boundary is case.calls[failed_at].boundary
        ):
            return failure
    return None


async def _resolved(value: object) -> object:
    return await value if inspect.isawaitable(value) else value
