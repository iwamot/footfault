"""A generator does the same through a stand-in as it does without one,
whatever the code sends or throws into it, and it fails at the same steps."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncGenerator, Callable, Generator, Iterator, Sequence
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, run


class Handled(Exception):
    pass


class Unhandled(Exception):
    pass


class Refused(Exception):
    pass


Log = list[object]


def goes_on(log: Log) -> Generator[object, object, str]:
    try:
        for item in "abc":
            try:
                log.append((yield item))
            except Handled:
                log.append((yield "handled"))
    finally:
        log.append("closed")
    return "returned"


def turns_it_into_another(log: Log) -> Generator[object, object, None]:
    try:
        log.append((yield "a"))
    except Handled as error:
        raise Unhandled from error


def ends(log: Log) -> Generator[object, object, str]:
    try:
        yield "a"
    except Handled:
        log.append("handled")
    return "returned"


async def goes_on_async(log: Log) -> AsyncGenerator[object, object]:
    try:
        for item in "abc":
            try:
                log.append((yield item))
            except Handled:
                log.append((yield "handled"))
    finally:
        log.append("closed")


async def turns_it_into_another_async(log: Log) -> AsyncGenerator[object, object]:
    try:
        log.append((yield "a"))
    except Handled as error:
        raise Unhandled from error


async def ends_async(log: Log) -> AsyncGenerator[object, object]:
    try:
        yield "a"
    except Handled:
        log.append("handled")


STEPS = ("next", "send", "throw handled", "throw unhandled", "close")
WAYS = [("next", *rest) for rest in itertools.product(STEPS, repeat=3)]


def said(error: Exception) -> object:
    if isinstance(error, StopIteration):
        return ("ended", error.value)
    return type(error)


def used(given: Generator[object, object, object], steps: Sequence[str]) -> Log:
    """What the code gets at each of the steps it takes."""
    take: dict[str, Callable[[], object]] = {
        "next": lambda: next(given),
        "send": lambda: given.send("sent"),
        "throw handled": lambda: given.throw(Handled()),
        "throw unhandled": lambda: given.throw(Unhandled()),
        "close": given.close,
    }
    got: Log = []
    for step in steps:
        try:
            got.append(take[step]())
        except (StopIteration, Handled, Unhandled, Refused) as error:
            got.append(said(error))
    return got


async def used_async(
    given: AsyncGenerator[object, object], steps: Sequence[str]
) -> Log:
    async def take(step: str) -> object:
        match step:
            case "next":
                return await anext(given)
            case "send":
                return await given.asend("sent")
            case "throw handled":
                return await given.athrow(Handled())
            case "throw unhandled":
                return await given.athrow(Unhandled())
            case _:
                return await given.aclose()

    got: Log = []
    for step in steps:
        try:
            got.append(await take(step))
        except (StopAsyncIteration, Handled, Unhandled, Refused) as error:
            got.append(said(error))
    return got


@pytest.mark.parametrize("make", [goes_on, turns_it_into_another, ends])
def test_a_generator_gets_what_it_would_without_a_stand_in(
    make: Callable[[Log], Generator[object, object, object]],
):
    for steps in WAYS:
        alone: Log = []
        api = SimpleNamespace(read=make)
        expected = used(api.read(alone), steps)

        log: Log = []
        (result,) = run(
            lambda log=log, steps=steps, api=api: used(api.read(log), steps),
            [Patch(api.read)],
        )

        assert (result.return_value, log) == (expected, alone), steps


@pytest.mark.parametrize(
    "make", [goes_on_async, turns_it_into_another_async, ends_async]
)
def test_an_async_generator_gets_what_it_would_without_a_stand_in(
    make: Callable[[Log], AsyncGenerator[object, object]],
):
    for steps in WAYS:
        alone: Log = []
        api = SimpleNamespace(read=make)
        expected = asyncio.run(used_async(api.read(alone), steps))

        log: Log = []
        (result,) = run(
            lambda log=log, steps=steps, api=api: used_async(api.read(log), steps),
            [Patch(api.read)],
        )

        assert (result.return_value, log) == (expected, alone), steps


FAILING = [
    Failure(Refused),
    Failure("lost", label="lost"),
]
# What each run gets for a next, a throw the generator handles, and a next.
EXPECTED = [
    ["a", "handled", "b"],
    [Refused, Handled, StopIteration],
    ["lost", "handled", "b"],
    ["a", Refused, StopIteration],
    ["a", "lost", "b"],
    ["a", "handled", Refused],
    ["a", "handled", "lost"],
]
TAKEN = ("next", "throw handled", "next")


def test_a_step_taken_by_a_throw_can_fail():
    api = SimpleNamespace(read=lambda: goes_on([]))
    runs = run(lambda: used(api.read(), TAKEN), [Patch(api.read, failures=FAILING)])

    ended = ("ended", None)
    assert [result.return_value for result in runs] == [
        [ended if got is StopIteration else got for got in result]
        for result in EXPECTED
    ]


def test_an_async_step_taken_by_a_throw_can_fail():
    api = SimpleNamespace(read=lambda: goes_on_async([]))

    async def target() -> Log:
        return await used_async(api.read(), TAKEN)

    runs = run(target, [Patch(api.read, failures=FAILING)])

    # One that has ended gives nothing for what is thrown into it.
    assert [result.return_value for result in runs] == [
        [
            {StopIteration: StopAsyncIteration, Handled: None}.get(got, got)
            for got in result
        ]
        for result in EXPECTED
    ]


def test_leaving_an_async_generator_open_takes_no_step():
    log: Log = []
    api = SimpleNamespace(read=goes_on_async)

    async def target() -> object:
        # Dropped here, it is closed by a task that ends with the loop.
        return await anext(api.read(log))

    (result,) = run(target, [Patch(api.read)])

    assert (result.return_value, len(result.calls()), log) == ("a", 1, ["closed"])


def test_what_is_thrown_past_an_answer_that_takes_nothing_comes_back():
    def read() -> Iterator[str]:
        yield "a"

    async def read_async() -> AsyncGenerator[str]:
        yield "a"

    class Plain:
        """An async iterable whose iterator is no generator."""

        def __aiter__(self) -> Plain:
            return self

        async def __anext__(self) -> str:
            return "a"

    api = SimpleNamespace(read=read, read_async=read_async)
    steps = ("next", "throw handled")

    (result,) = run(
        lambda: used(api.read(), steps), [Patch(api.read, fake=lambda: "ab")]
    )
    (later,) = run(
        lambda: used_async(api.read_async(), steps),
        [Patch(api.read_async, fake=Plain)],
    )

    assert result.return_value == later.return_value == ["a", Handled]


def test_what_is_thrown_at_the_end_a_failure_hides_comes_back():
    async def read_async() -> AsyncGenerator[str]:
        yield "a"

    def read() -> Generator[str]:
        yield "a"

    api = SimpleNamespace(read=read, read_async=read_async)
    steps = ("next", "next", "throw handled")
    lost = Failure("lost", label="lost")

    *_, result = run(
        lambda: used(api.read(), steps), [Patch(api.read, failures=[lost])]
    )
    *_, later = run(
        lambda: used_async(api.read_async(), steps),
        [Patch(api.read_async, failures=[lost])],
    )

    assert result.return_value == later.return_value == ["a", "lost", Handled]
