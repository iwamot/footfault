"""What a case, an error, and a traceback tell whoever writes the test."""

from __future__ import annotations

import contextlib
import inspect
import traceback
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from footfault import Boundary, Call, Case, Failure, cases, raises, returns


class Refused(Exception):
    pass


class Awaited:
    """A call that is an object, awaited like a function."""

    async def __call__(self) -> str:
        return "real"


def test_a_case_gives_the_calls_to_a_boundary_that_failed():
    store = SimpleNamespace(put=lambda name: None, drop=lambda name: None)
    mirror = SimpleNamespace(put=lambda name: None)
    to_store, to_mirror, drop = boundaries = [
        Boundary(owner, name, failures=[raises(OSError)])
        for owner, name in ((store, "put"), (mirror, "put"), (store, "drop"))
    ]

    def target() -> None:
        for put in (lambda: store.put("a"), lambda: mirror.put("b")):
            try:
                put()
            except OSError:
                with contextlib.suppress(OSError):
                    store.drop("a")

    def names(calls: list[Call]) -> list[object]:
        return [call.args[0] for call in calls]

    seen = [
        [names(case.failed(which)) for which in ("put", to_store, to_mirror, drop)]
        for case in cases(target, boundaries)
    ]

    assert seen == [
        [[], [], [], []],
        [["a"], ["a"], [], []],
        [["b"], [], ["b"], []],
        [["a"], ["a"], [], ["a"]],
        [["b"], [], ["b"], ["a"]],
    ]


def test_a_case_gives_every_call_to_a_boundary():
    store = SimpleNamespace(put=lambda name: None, drop=lambda name: None)
    mirror = SimpleNamespace(put=lambda name: None)
    to_store, to_mirror, drop = boundaries = [
        Boundary(owner, name, failures=[raises(OSError)] if owner is store else [])
        for owner, name in ((store, "put"), (mirror, "put"), (store, "drop"))
    ]

    def target() -> None:
        for name in ("a", "b"):
            try:
                store.put(name)
            except OSError:
                with contextlib.suppress(OSError):
                    store.put(name)
            mirror.put(name.upper())

    def names(calls: list[Call]) -> list[object]:
        return [call.args[0] for call in calls]

    seen = [
        [names(case.calls_to(which)) for which in ("put", to_store, to_mirror, drop)]
        for case in cases(target, boundaries)
    ]

    assert seen == [
        [["a", "A", "b", "B"], ["a", "b"], ["A", "B"], []],
        [["a", "a", "A", "b", "B"], ["a", "a", "b"], ["A", "B"], []],
        [["a", "A", "b", "b", "B"], ["a", "b", "b"], ["A", "B"], []],
        [["a", "a", "A", "b", "B"], ["a", "a", "b"], ["A", "B"], []],
        [["a", "a", "A", "b", "b", "B"], ["a", "a", "b", "b"], ["A", "B"], []],
        [["a", "A", "b", "b", "B"], ["a", "b", "b"], ["A", "B"], []],
    ]


def test_each_step_of_a_stream_is_a_call_to_its_boundary():
    api = SimpleNamespace(lines=lambda: iter(["x", "y"]), close=lambda: None)

    def target() -> list[str]:
        got = list(api.lines())
        api.close()
        return got

    stream = Boundary(api, "lines", answer=lambda: (line for line in ("x", "y")))
    (case,) = cases(target, [stream, Boundary(api, "close")])

    steps = case.calls_to("lines")
    assert case.result == ["x", "y"]
    assert steps == [call for call in case.calls if call.boundary is stream]
    assert [call.step for call in steps] == list(range(len(steps)))
    assert len(steps) > 1


@pytest.mark.parametrize("ask", [Case.calls_to, Case.failed])
def test_asking_for_a_boundary_that_is_not_given_is_refused(
    ask: Callable[[Case[str], Boundary | str], list[Call]],
):
    outside = SimpleNamespace(read=lambda: "real", close=lambda: None)
    given = [Boundary(outside, "read"), Boundary(outside, "close")]
    (case,) = cases(lambda: outside.read(), given)

    # One that is given and was not called, or did not fail, is no mistake.
    assert ask(case, "close") == []
    with pytest.raises(ValueError, match="No boundary given to `cases` is raed"):
        ask(case, "raed")
    with pytest.raises(
        ValueError, match=r"No boundary given to `cases` is SimpleNamespace.r"
    ):
        ask(case, Boundary(outside, "read"))


class Sender:
    def send(self, text: str) -> str:
        return text


ANSWERS: dict[str, Callable[..., object]] = {
    "function": lambda text: text,
    "coroutine": Awaited(),
    "written in C": len,
}


def swallowed() -> str:
    try:
        return Sender().send("a") + Sender().send("b")
    except (TypeError, Refused):
        return "failed"


def turned_into_another() -> str:
    try:
        return Sender().send("a")
    except TypeError as error:
        raise RuntimeError from error


def let_through() -> str:
    return Sender().send("a")


@pytest.mark.parametrize("target", [swallowed, turned_into_another, let_through])
@pytest.mark.parametrize("answer", ANSWERS)
def test_an_answer_that_does_not_take_the_arguments_stops_the_runs(
    answer: str, target: Callable[[], str]
):
    boundary = Boundary(
        Sender, "send", answer=ANSWERS[answer], failures=[raises(Refused)]
    )

    with pytest.raises(TypeError, match="argument") as caught:
        next(cases(target, [boundary]))

    assert caught.value.__notes__ == [
        (
            "footfault: the answer of Sender.send does not take the arguments the"
            " call was made with. With a class as the owner, they start with the"
            " instance, or the class for a class method."
        ),
        "footfault: no call failing",
    ]


def test_an_answer_that_raises_of_itself_is_left_to_the_code():
    def refuse(_: Sender, text: str) -> str:
        raise TypeError(text)

    unbound = cast("Callable[..., str]", Sender.send)

    for answer in (refuse, lambda *_: unbound("a")):
        boundary = Boundary(Sender, "send", answer=answer)
        assert [case.result for case in cases(swallowed, [boundary])] == ["failed"]


def test_an_answer_an_instance_holds_is_not_told_of_the_class():
    sender = Sender()
    boundary = Boundary(sender, "send", answer=lambda: "a")

    with pytest.raises(TypeError) as caught:
        next(cases(lambda: sender.send("a"), [boundary]))

    assert caught.value.__notes__[0].endswith("the call was made with.")


def unbuilt() -> str:
    raise KeyError("text")


@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("kind", ["function", "coroutine", "stream", "async stream"])
@pytest.mark.parametrize("reaction", ["swallows", "turns", "lets through"])
def test_a_return_value_that_cannot_be_built_stops_the_runs(
    reaction: str, kind: str, answered: bool
):
    outside = SimpleNamespace(
        read={
            "function": lambda: "real",
            "coroutine": read_async,
            "stream": items,
            "async stream": items_async,
        }[kind]
    )

    async def read() -> object:
        given = outside.read()
        if kind == "coroutine":
            return await given
        if kind == "stream":
            return list(given)
        if kind == "async stream":
            return [item async for item in given]
        return given

    async def target() -> object:
        try:
            return await read()
        except KeyError as error:
            if reaction == "swallows":
                return "failed"
            if reaction == "turns":
                raise RuntimeError from error
            raise

    lost = returns("lost", unbuilt, answered=answered)
    runs = cases(target, [Boundary(outside, "read", failures=[lost, raises(Refused)])])
    next(runs)

    with pytest.raises(KeyError, match="text") as caught:
        next(runs)

    # A comprehension is a place of its own before Python 3.12, so how many
    # callers there are differs.
    built, run, made, *callers, _ = caught.value.__notes__
    assert built.startswith("footfault: raised by the `make` of `returns` for 'lost")
    assert run.startswith("footfault: call #0 to SimpleNamespace.read")
    assert made.startswith("footfault: call #0 was made at ")
    assert callers
    assert all(caller.startswith("footfault:     from ") for caller in callers)
    assert list(runs) == []


@pytest.mark.parametrize("caught_by_code", [False, True])
def test_the_first_value_that_cannot_be_built_is_told_as_it_was_raised(
    caught_by_code: bool,
):
    outside = SimpleNamespace(read=lambda: "real")
    raised: list[KeyError] = []

    def unbuilt() -> str:
        raised.append(KeyError(len(raised)))
        raise raised[-1] from ValueError()

    def target() -> None:
        for _ in range(2):
            try:
                outside.read()
            except KeyError:
                if not caught_by_code:
                    raise

    lost = returns("lost", unbuilt)

    with pytest.raises(KeyError) as caught:
        list(cases(target, [Boundary(outside, "read", failures=[lost])]))

    assert len(raised) == 1
    assert caught.value is raised[0]
    assert len(caught.value.__notes__) == 4
    if not caught_by_code:
        assert isinstance(caught.value.__cause__, ValueError)
    shown = [entry for entry in caught.traceback if not entry.ishidden(caught)]
    assert {Path(entry.path) for entry in shown} == {Path(__file__)}


def test_an_exception_a_failure_of_ones_own_raises_is_left_to_the_code():
    def refuse(*_: object) -> str:
        raise TypeError

    refused = Failure("refused", refuse)
    _, *failed = cases(swallowed, [Boundary(Sender, "send", failures=[refused])])

    assert [case.result for case in failed] == ["failed", "failed"]


@contextlib.contextmanager
def opened() -> Generator[str]:
    yield "real"


def items() -> Iterator[str]:
    yield "real"


async def items_async() -> AsyncIterator[str]:
    yield "real"


async def read_async() -> str:
    return "real"


@contextlib.asynccontextmanager
async def opened_async() -> AsyncGenerator[str]:
    yield "real"


@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize(
    "call",
    [
        lambda: "real",
        items,
        opened,
        read_async,
        Awaited(),
        lambda: read_async(),  # a function that is not async itself
        items_async,
        opened_async,
    ],
)
def test_pytest_leaves_footfault_out_of_what_it_shows_of_an_escape(
    call: Callable[[], object], answered: bool
):
    outside = SimpleNamespace(read=call)

    async def target() -> object:
        given = outside.read()
        if inspect.isawaitable(given):
            return await given
        if inspect.isasyncgen(given):
            return [item async for item in given]
        if isinstance(given, contextlib.AbstractAsyncContextManager):
            async with given as opened:
                return opened
        if isinstance(given, contextlib.AbstractContextManager):
            with given as opened:
                return opened
        return list(cast("Iterator[str]", given))

    runs = cases(
        target,
        [Boundary(outside, "read", failures=[raises(Refused, answered=answered)])],
    )
    next(runs)
    with pytest.raises(Refused) as caught:
        next(runs)

    source = inspect.getfile(cases)
    frames = [
        frame
        for frame, _ in traceback.walk_tb(caught.value.__traceback__)
        if frame.f_code.co_filename == source
    ]
    assert frames
    assert [
        f.f_code.co_name for f in frames if not f.f_locals.get("__tracebackhide__")
    ] == []
