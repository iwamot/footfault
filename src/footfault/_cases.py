"""Runs of code with one of its outside calls failing at a time."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Callable,
    Generator,
    Iterator,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Failure:
    """One way a call fails: `act` stands in for the call when it fails."""

    label: str
    act: Callable[..., object]


def raises(make: Callable[[], BaseException]) -> Failure:
    """
    A failure that raises the exception `make` builds.

    Args:
        make (Callable[[], BaseException]): Builds a fresh exception each
            time the call fails.

    Returns:
        Failure: The failure, labelled with the exception's repr.
    """

    def act(*_: object, **__: object) -> object:
        raise make()

    return Failure(repr(make()), act)


def returns(label: str, make: Callable[[], object]) -> Failure:
    """
    A failure the call reports in what it returns, such as an exit code.

    Args:
        label (str): How the failure is named in a case.
        make (Callable[[], object]): Builds what the call returns when it
            fails, or what a stream gives in place of its item.

    Returns:
        Failure: The failure.
    """
    return Failure(label, lambda *_, **__: make())


# Compared by identity: two boundaries alike are still two places.
@dataclass(frozen=True, eq=False)
class Boundary:
    """
    Where code reaches the outside world, and how that call is answered.

    While a run goes, `owner.name` is replaced by a stand-in that records
    each call and answers it with `answer`, unless it is the call that run
    fails, which `failures` answers instead. The owner can be a module, a
    class, or an instance.

    A boundary that is an `async def` gets a stand-in that is one too, and
    `answer` or a failure may give a plain value or an awaitable. A boundary
    that is an async generator function is a stream: `answer` gives an
    async iterable, and each item taken from the stream, as well as the
    step that finds it has ended, counts as a call of its own. Closing the
    stream closes the answer, as does a failure that raises.
    """

    owner: object
    name: str
    answer: Callable[..., object]
    failures: Sequence[Failure]

    def __str__(self) -> str:
        owner = getattr(self.owner, "__name__", type(self.owner).__name__)
        return f"{owner}.{self.name}"


@dataclass(frozen=True)
class Call:
    """One call a run made: its boundary, its arguments, and for a stream,
    which of its steps it was, counted from 0."""

    boundary: Boundary
    args: tuple[object, ...]
    kwargs: dict[str, object]
    step: int | None = None

    def __str__(self) -> str:
        step = "" if self.step is None else f" step {self.step}"
        return f"{self.boundary}{step}"


@dataclass
class Case:
    """One run: the calls it made, which one failed and how, and its result."""

    failed_at: int | None = None
    failure: Failure | None = None
    calls: list[Call] = field(default_factory=list)
    result: object = None

    @property
    def failed_call(self) -> Call | None:
        """
        The call this run failed.

        None for the run with none failing, and for a run that ended before
        it made the call it was to fail.
        """
        if self.failed_at is None or self.failed_at >= len(self.calls):
            return None
        return self.calls[self.failed_at]

    def __str__(self) -> str:
        if self.failed_at is None or self.failure is None:
            return "no call failing"
        failing = f"failing with {self.failure.label}"
        if self.failed_call is None:
            return (
                f"call #{self.failed_at} {failing}, which the run ended before making"
            )
        return f"call #{self.failed_at} to {self.failed_call} {failing}"


def cases(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    *,
    before: Callable[[], object] = lambda: None,
) -> Iterator[Case]:
    """
    Run `target` with no call failing, then once per call and failure.

    The first case is the run with every call answered. Each later case
    fails one call of that first run, in one of the ways its boundary
    lists, and answers the rest. A target that returns a coroutine is run
    to its end on a new event loop, so the cases are taken from code that
    is not itself running on one.

    Each case is yielded as soon as its run ends, so state the run left
    behind can be checked before the next run starts.

    Args:
        target (Callable[[], object]): Runs the code under test.
        boundaries (Sequence[Boundary]): The calls to answer and fail.
        before (Callable[[], object]): Runs ahead of every run, to forget
            what an earlier run left behind, such as a cache.

    Returns:
        Iterator[Case]: The runs, the one with no call failing first.

    Raises:
        Exception: An exception that escapes `target`, with a note naming
            the case it escaped from.
    """
    happy = _run(target, boundaries, before, Case())
    yield happy
    for position, call in enumerate(happy.calls):
        for failure in call.boundary.failures:
            yield _run(target, boundaries, before, Case(position, failure))


def _run(
    target: Callable[[], object],
    boundaries: Sequence[Boundary],
    before: Callable[[], object],
    case: Case,
) -> Case:
    with _replaced(boundaries, case):
        before()
        try:
            result = target()
            if inspect.iscoroutine(result):
                result = asyncio.run(result)
            case.result = result
        except Exception as error:
            error.add_note(f"footfault: {case}")
            raise
    return case


@contextmanager
def _replaced(boundaries: Sequence[Boundary], case: Case) -> Generator[None]:
    # What the owner holds itself is put back as it was held, so a
    # staticmethod stays one. A method found through an instance's class is
    # put back by removing the stand-in, so the instance is left as it was
    # rather than holding a bound method of its own.
    saved = [
        (b, getattr(b.owner, "__dict__", {}).get(b.name, _NOT_OWN)) for b in boundaries
    ]
    for boundary, _ in saved:
        original = getattr(boundary.owner, boundary.name)
        setattr(boundary.owner, boundary.name, _stand_in(boundary, original, case))
    try:
        yield
    finally:
        for boundary, held in reversed(saved):
            if held is _NOT_OWN:
                delattr(boundary.owner, boundary.name)
            else:
                setattr(boundary.owner, boundary.name, held)


_NOT_OWN = object()


def _stand_in(
    boundary: Boundary, original: Callable[..., object], case: Case
) -> Callable[..., object]:
    if inspect.isasyncgenfunction(original):

        def stream(*args: object, **kwargs: object) -> AsyncIterator[object]:
            return _stream(boundary, case, args, kwargs)

        return stream

    def call(*args: object, **kwargs: object) -> object:
        failure = _record(case, Call(boundary, args, kwargs))
        if failure is not None:
            return failure.act(*args, **kwargs)
        return boundary.answer(*args, **kwargs)

    if not inspect.iscoroutinefunction(original):
        return call

    async def call_async(*args: object, **kwargs: object) -> object:
        return await _resolved(call(*args, **kwargs))

    return call_async


async def _stream(
    boundary: Boundary,
    case: Case,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> AsyncIterator[object]:
    answer = boundary.answer(*args, **kwargs)
    if not isinstance(answer, AsyncIterable):
        raise TypeError(f"The answer for the stream {boundary} is not async iterable")
    items = aiter(answer)
    try:
        step = 0
        while True:
            failure = _record(case, Call(boundary, args, kwargs, step))
            step += 1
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
    finally:
        # The stream ends here, whether taken to its end, closed early, or
        # failed, and the answer ends with it, as the real stream would.
        close = getattr(items, "aclose", None)
        if close is not None:
            await close()


def _record(case: Case, call: Call) -> Failure | None:
    """Record a call, and give the failure it meets if it is the one to fail."""
    case.calls.append(call)
    return case.failure if len(case.calls) - 1 == case.failed_at else None


async def _resolved(value: object) -> object:
    return await value if inspect.isawaitable(value) else value
