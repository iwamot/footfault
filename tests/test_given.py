"""A function that is not async but gives what an async one does fails as the
async one does, whatever the code does with what it is given."""

from __future__ import annotations

import asyncio
import copy
import functools
import itertools
from collections.abc import AsyncIterator, Callable, Coroutine, Generator
from types import SimpleNamespace, TracebackType
from typing import Self

import pytest

from footfault import Boundary, Failure, cases, raises, returns


class Refused(Exception):
    pass


def wrapped(call: Callable[..., object]) -> Callable[..., object]:
    @functools.wraps(call)
    def plain(*args: object) -> object:
        return call(*args)

    return plain


def as_it_is(call: Callable[..., object]) -> Callable[..., object]:
    return call


class Service:
    """Notes what reaches it, through calls that `wrap` wraps."""

    def __init__(self, wrap: Callable[[Callable[..., object]], object]) -> None:
        self.reached: list[object] = []
        self.api = SimpleNamespace(
            send=wrap(self._send), read=wrap(self._read), note=lambda: "noted"
        )

    async def _send(self, text: str) -> str:
        self.reached.append(text)
        await asyncio.sleep(0)
        return text

    async def _read(self) -> AsyncIterator[int]:
        try:
            for item in range(2):
                self.reached.append(item)
                yield item
        finally:
            self.reached.append("closed")


async def apart(api: SimpleNamespace) -> object:
    try:
        sending = api.send("a")
    except Refused:
        return "refused as it is called"
    try:
        return await sending
    except Refused:
        return "refused as it is awaited"


async def together(api: SimpleNamespace) -> object:
    sent = await asyncio.gather(api.send("a"), api.send("b"), return_exceptions=True)
    return [repr(each) for each in sent]


async def as_tasks(api: SimpleNamespace) -> object:
    tasks = [asyncio.create_task(api.send(text)) for text in "ab"]
    return [repr(each) for each in await asyncio.gather(*tasks, return_exceptions=True)]


async def retried(api: SimpleNamespace) -> object:
    for text in "abc":
        try:
            return await api.send(text)
        except Refused:
            continue
    return "gave up"


async def read_twice(api: SimpleNamespace) -> object:
    read: list[object] = []
    for _ in range(2):
        try:
            items = api.read()
        except Refused:
            read.append("refused as it is called")
            continue
        try:
            async for item in items:
                read.append(item)
        except Refused:
            read.append("refused")
    return read


async def left_early(api: SimpleNamespace) -> object:
    items = api.read()
    try:
        return await anext(items)
    except Refused:
        return "refused"
    finally:
        await items.aclose()


async def every(api: SimpleNamespace) -> object:
    done = [await apart(api)]
    for _ in range(2):
        try:
            done.append(api.note())
        except Refused:
            done.append("refused as it is called")
    return [*done, await read_twice(api), await retried(api)]


def bad(**how: bool) -> Failure:
    return returns("bad", lambda: "bad", **how)


def refused(**how: bool) -> Failure:
    return raises(Refused, **how)


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("second", [False, True, "all"])
@pytest.mark.parametrize(
    ("make", "lasting", "answered"),
    list(itertools.product([refused, bad], [False, True], [False, True])),
)
@pytest.mark.parametrize(
    "use", [apart, together, as_tasks, retried, read_twice, left_early, every]
)
def test_a_function_that_gives_a_coroutine_or_a_stream_fails_as_an_async_one(
    use: Callable[[SimpleNamespace], Coroutine[object, object, object]],
    make: Callable[..., Failure],
    lasting: bool,
    answered: bool,
    second: bool,
):
    def runs(wrap: Callable[[Callable[..., object]], object]) -> list[object]:
        service = Service(wrap)
        failure = make(lasting=lasting, answered=answered)
        boundaries = [
            Boundary(service.api, name, failures=[failure])
            for name in ("send", "read", "note")
        ]
        return [
            (
                str(case),
                case.result,
                [(str(call), call.args, call.failure is None) for call in case.calls],
                list(service.reached),
            )
            for case in cases(
                lambda: use(service.api),
                boundaries,
                before=service.reached.clear,
                second_failures="all" if second == "all" else bool(second),
            )
        ]

    assert runs(wrapped) == runs(as_it_is)


def test_a_function_that_makes_calls_before_it_gives_a_stream_fails_as_it_is_called():
    service = Service(as_it_is)
    api = service.api
    api.sign = lambda: "signed"

    def read_signed() -> object:
        api.sign()
        return api.read()

    api.read_signed = read_signed

    async def target() -> object:
        try:
            return [item async for item in api.read_signed()]
        except Refused:
            return "refused"

    boundaries = [
        Boundary(api, name, failures=[raises(Refused)])
        for name in ("read_signed", "sign")
    ]

    runs = [(str(case), case.result) for case in cases(target, boundaries)]

    named = "to SimpleNamespace.{} failing with Refused()"
    assert runs == [
        ("no call failing", [0, 1]),
        ("call #0 " + named.format("read_signed"), "refused"),
        ("call #1 " + named.format("sign"), "refused"),
    ]


class Request(Coroutine[object, object, str]):
    """Sent once it is awaited or entered, as a request of aiohttp is."""

    def __init__(self, log: list[str]) -> None:
        self._log = log
        self._sending = self._send()

    async def _send(self) -> str:
        self._log.append("sent")
        await asyncio.sleep(0)
        return "real"

    def send(self, value: object, /) -> object:
        return self._sending.send(value)

    def throw(
        self,
        typ: type[BaseException] | BaseException,
        val: object = None,
        tb: TracebackType | None = None,
    ) -> object:
        raise AssertionError("asyncio waits by `__await__` or sends to the end")

    def close(self) -> None:
        self._sending.close()

    def __await__(self) -> Generator[object, None, str]:
        return self._sending.__await__()

    async def __aenter__(self) -> str:
        return await self._sending

    async def __aexit__(self, *_: object) -> None:
        self._log.append("closed")


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize(
    ("way", "left"),
    [("await", ["sent"]), ("task", ["sent"]), ("enter", ["sent", "closed"])],
)
@pytest.mark.parametrize(
    ("make", "gives"), [(refused, "refused"), (bad, "bad")], ids=["raises", "returns"]
)
def test_a_request_whose_answer_is_lost_is_sent_however_the_code_waits_for_it(
    way: str, left: list[str], make: Callable[..., Failure], gives: str
):
    log: list[str] = []
    api = SimpleNamespace(get=lambda: Request(log))

    async def target() -> object:
        try:
            if way == "enter":
                async with api.get() as answer:
                    return answer
            if way == "task":
                return await asyncio.create_task(api.get())
            return await api.get()
        except Refused:
            return "refused"

    boundary = Boundary(api, "get", failures=[make(answered=True)])
    runs = [
        (case.result, list(log)) for case in cases(target, [boundary], before=log.clear)
    ]

    assert runs == [("real", left), (gives, left)]


def test_a_request_whose_answer_is_lost_can_be_cancelled():
    log: list[str] = []
    api = SimpleNamespace(get=lambda: Request(log))

    async def target() -> object:
        try:
            return await api.get()
        except Refused:
            return "refused"

    async def cancelling() -> object:
        if len(runs) == 0:
            return await target()
        asking = asyncio.create_task(api.get())
        await asyncio.sleep(0)
        asking.cancel()
        (ended,) = await asyncio.gather(asking, return_exceptions=True)
        return type(ended)

    runs: list[object] = []
    boundary = Boundary(api, "get", failures=[refused(answered=True)])
    for case in cases(cancelling, [boundary]):
        runs.append(case.result)

    assert runs == ["real", asyncio.CancelledError]
    assert log == ["sent", "sent"]


class Counter:
    def __init__(self) -> None:
        self.count = 0

    def add(self) -> Self:
        self.count += 1
        return self


@pytest.mark.parametrize("copied", [copy.copy, copy.deepcopy])
def test_a_copy_of_an_instance_makes_its_own_calls_where_its_class_is_named(
    copied: Callable[[Counter], Counter],
):
    counter = Counter()

    (run,) = cases(lambda: copied(counter).add().count, [Boundary(Counter, "add")])

    assert (run.result, len(run.calls), counter.count) == (1, 1, 0)
