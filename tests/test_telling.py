"""What a case, an error, and a traceback tell whoever writes the test."""

from __future__ import annotations

import contextlib
import inspect
import traceback
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator
from types import SimpleNamespace
from typing import cast

import pytest

from footfault import Boundary, Call, cases, raises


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
        for case in cases(target, boundaries, second_failures=True)
    ]

    assert seen == [
        [[], [], [], []],
        [["a"], ["a"], [], []],
        [["a"], ["a"], [], ["a"]],
        [["b"], [], ["b"], []],
        [["b"], [], ["b"], ["a"]],
    ]


def test_asking_for_a_boundary_that_is_not_given_is_refused():
    outside = SimpleNamespace(read=lambda: "real")
    (case,) = cases(lambda: outside.read(), [Boundary(outside, "read")])

    assert case.failed("read") == []
    with pytest.raises(ValueError, match="No boundary given to `cases` is raed"):
        case.failed("raed")
    with pytest.raises(
        ValueError, match=r"No boundary given to `cases` is SimpleNamespace.r"
    ):
        case.failed(Boundary(outside, "read"))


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
