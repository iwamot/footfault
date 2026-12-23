"""A function that is not async but gives what an async one does fails as the
async one does, whatever the code does with what it is given."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import itertools
import types
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Coroutine,
    Generator,
)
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

    async def _read(self, count: int) -> AsyncIterator[int]:
        try:
            for item in range(count):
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
            items = api.read(2)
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
    items = api.read(2)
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


def bad(*, lasting: bool = False, answered: bool = False) -> Failure:
    return returns("bad", lambda: "bad", lasting=lasting, answered=answered)


def refused(*, lasting: bool = False, answered: bool = False) -> Failure:
    return raises(Refused, lasting=lasting, answered=answered)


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
        return api.read(2)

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

    named = "to SimpleNamespace.{}() failing with Refused()"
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


class Lines:
    """Reads lines, by a generator held in each of the ways code holds one."""

    def __init__(self, held: str) -> None:
        self.log: list[object] = []
        ways: dict[str, Callable[[], object]] = {
            "function": self._lines,
            "partial": functools.partial(functools.partial(self._lines)),
            "object": Calling(self._lines),
            "decorated": wrapped(self._lines),
        }
        self.api = SimpleNamespace(lines=ways[held])

    def _lines(self) -> Generator[str, object, str]:
        try:
            for line in "ab":
                self.log.append((yield line))
        finally:
            self.log.append("closed")
        return "whole"


class Calling:
    def __init__(self, lines: Callable[[], Generator[str, object, str]]) -> None:
        self._lines = lines

    def __call__(self) -> Generator[str, object, str]:
        yield from self._lines()
        return "whole"


HELD = ["function", "partial", "object", "decorated"]


@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("held", HELD)
def test_each_step_of_a_generator_fails_on_its_own(held: str, answered: bool):
    lines = Lines(held)

    def target() -> object:
        read: list[object] = []
        try:
            given = lines.api.lines()
        except Refused:
            return "refused as it is called"
        try:
            read.extend(iter(given))
        except Refused:
            read.append("refused")
        return read

    def one_by_one() -> object:
        read: list[object] = []
        given = lines.api.lines()
        while True:
            try:
                read.append(next(given))
            except StopIteration as end:
                return [*read, end.value]
            except Refused:
                return [*read, "refused"]

    boundary = Boundary(lines.api, "lines", failures=[refused(answered=answered)])
    runs = [
        (case.result, [call.step for call in case.calls], lines.log[-1])
        for case in cases(one_by_one, [boundary], before=lines.log.clear)
    ]

    assert runs == [
        (["a", "b", "whole"], [0, 1, 2], "closed"),
        (["refused"], [0], "closed"),
        (["a", "refused"], [0, 1], "closed"),
        (["a", "b", "refused"], [0, 1, 2], "closed"),
    ]
    assert "refused as it is called" not in [
        case.result for case in cases(target, [boundary])
    ]


@pytest.mark.parametrize("lasting", [False, True])
def test_a_generator_gives_what_a_failure_returns_and_lasts_from_there(lasting: bool):
    lines = Lines("decorated")
    boundary = Boundary(lines.api, "lines", failures=[bad(lasting=lasting)])

    def target() -> object:
        return [list(lines.api.lines()) for _ in range(2)]

    runs = [case.result for case in cases(target, [boundary])]

    later = ["bad", "bad", "bad"] if lasting else ["a", "b"]
    ended = ["a", "b", "bad"]
    assert runs[:4] == [
        [["a", "b"], ["a", "b"]],
        [["bad", *(["bad", "bad"] if lasting else ["b"])], later],
        [["a", "bad", *(["bad"] if lasting else [])], later],
        [ended, later],
    ]


@pytest.mark.parametrize("held", ["function", "decorated"])
def test_a_generator_gets_what_the_code_sends_it(held: str):
    lines = Lines(held)

    def target() -> object:
        given = lines.api.lines()
        return [next(given), given.send("sent"), next(given, "ended")]

    (run,) = cases(target, [Boundary(lines.api, "lines")])

    assert run.result == ["a", "b", "ended"]
    assert lines.log == ["sent", None, "closed"]


def test_an_answer_that_takes_nothing_sent_goes_on():
    async def letters() -> AsyncIterator[str]:
        for letter in "ab":
            yield letter

    class Plain:
        """An async iterator that is no generator."""

        def __init__(self) -> None:
            self._items = letters()

        def __aiter__(self) -> Self:
            return self

        async def __anext__(self) -> str:
            return await anext(self._items)

    lines = Lines("function")
    api = SimpleNamespace(read=letters)

    def target() -> object:
        given = lines.api.lines()
        return [next(given), given.send("sent")]

    async def reading() -> object:
        given = api.read()
        return [await anext(given), await given.asend("sent")]

    (run,) = cases(target, [Boundary(lines.api, "lines", answer=lambda: "ab")])
    (later,) = cases(reading, [Boundary(api, "read", answer=Plain)])
    assert run.result == later.result == ["a", "b"]


def test_a_generator_that_is_kept_elsewhere_is_closed_and_keeps_its_arguments():
    kept: list[Generator[str]] = []

    def count(start: str, *, end: str) -> Generator[str]:
        yield start
        yield end

    def keep(start: str, *, end: str) -> Generator[str]:
        kept.append(count(start, end=end))
        return kept[-1]

    api = SimpleNamespace(count=keep)

    def target() -> object:
        given = api.count("a", end="b")
        first = next(given)
        given.close()
        return first

    (run,) = cases(target, [Boundary(api, "count")])

    assert (run.result, next(kept[0], "ended")) == ("a", "ended")
    (call,) = run.calls
    assert (call.args, call.kwargs, call.step) == (("a",), {"end": "b"}, 0)


def test_a_coroutine_written_as_a_generator_fails_where_it_is_awaited():
    @types.coroutine
    def old() -> Generator[object, None, str]:
        yield from asyncio.sleep(0).__await__()
        return "real"

    api = SimpleNamespace(old=wrapped(old))

    async def target() -> object:
        return await api.old()

    (run,) = cases(target, [Boundary(api, "old")])

    assert (run.result, [call.step for call in run.calls]) == ("real", [None])


def test_an_async_generator_gets_what_the_code_sends_it():
    log: list[object] = []

    async def read() -> AsyncGenerator[str, object]:
        log.append((yield "a"))
        yield "b"

    api = SimpleNamespace(read=read)

    async def target() -> object:
        given = api.read()
        return [await anext(given), await given.asend("sent")]

    (run,) = cases(target, [Boundary(api, "read")])

    assert (run.result, log) == (["a", "b"], ["sent"])


@pytest.mark.parametrize("held", HELD)
def test_a_generator_left_early_closes_its_answer(held: str):
    lines = Lines(held)

    def target() -> object:
        given = lines.api.lines()
        first = next(given)
        given.close()
        return first, list(lines.log)

    (run,) = cases(target, [Boundary(lines.api, "lines")])

    assert run.result == ("a", ["closed"])


def test_an_answer_for_a_generator_is_any_iterable():
    lines = Lines("function")

    def target() -> list[str]:
        return list(lines.api.lines())

    (run,) = cases(target, [Boundary(lines.api, "lines", answer=lambda: ["c"])])
    assert run.result == ["c"]
    with pytest.raises(TypeError, match="the generator SimpleNamespace.lines is not"):
        next(cases(target, [Boundary(lines.api, "lines", answer=lambda: None)]))


class Connecting:
    """Opens a connection as it is entered, in a `with` or an `async with`."""

    def __init__(self) -> None:
        self.log: list[str] = []
        self.api = SimpleNamespace(
            connect=self._connect, connect_async=self._connect_async
        )

    @contextlib.contextmanager
    def _connect(self) -> Generator[str]:
        self.log.append("opened")
        try:
            yield "real"
        finally:
            self.log.append("closed")

    @contextlib.asynccontextmanager
    async def _connect_async(self) -> AsyncGenerator[str]:
        with self._connect() as connection:
            await asyncio.sleep(0)
            yield connection


@contextlib.contextmanager
def lent(log: list[str]) -> Generator[str]:
    log.append("lent")
    yield "instead"
    log.append("back")


@contextlib.asynccontextmanager
async def lent_async(log: list[str]) -> AsyncGenerator[str]:
    with lent(log) as instead:
        yield instead


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("name", ["connect", "connect_async"])
@pytest.mark.parametrize("lasting", [False, True])
@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("how", ["raises", "returns", "returns one to enter"])
def test_what_is_entered_later_fails_as_it_is_entered(
    how: str, answered: bool, lasting: bool, name: str
):
    connecting = Connecting()
    log = connecting.log
    lend = lent if name == "connect" else lent_async
    failure = {
        "raises": lambda: refused(answered=answered, lasting=lasting),
        "returns": lambda: bad(answered=answered, lasting=lasting),
        "returns one to enter": lambda: returns(
            "lent", lambda: lend(log), answered=answered, lasting=lasting
        ),
    }[how]()
    fails, leaves = {
        "raises": ("refused", []),
        "returns": ("bad", []),
        "returns one to enter": ("instead", ["lent", "back"]),
    }[how]

    async def target() -> list[object]:
        got: list[object] = []
        for _ in range(2):
            given = getattr(connecting.api, name)()
            try:
                if name == "connect":
                    with given as connection:
                        got.append(connection)
                else:
                    async with given as connection:
                        got.append(connection)
            except Refused:
                got.append("refused")
        return got

    boundary = Boundary(connecting.api, name, failures=[failure])
    runs = [
        (case.result, list(log)) for case in cases(target, [boundary], before=log.clear)
    ]

    real = ["opened", "closed"]
    failed = [*(real if answered else []), *leaves]
    assert runs == [
        (["real", "real"], real * 2),
        ([fails, fails], failed * 2) if lasting else ([fails, "real"], failed + real),
        (["real", fails], real + failed),
    ]


def test_what_is_entered_in_place_of_an_answer_can_keep_an_exception_in():
    connecting = Connecting()
    instead = returns("quiet", lambda: contextlib.suppress(KeyError))

    def target() -> str:
        with connecting.api.connect():
            raise KeyError
        return "went on"

    runs = cases(target, [Boundary(connecting.api, "connect", failures=[instead])])

    with pytest.raises(KeyError):
        next(runs)

    def keeping() -> str:
        try:
            return target()
        except KeyError:
            return "raised"

    runs = cases(keeping, [Boundary(connecting.api, "connect", failures=[instead])])
    assert [case.result for case in runs] == ["raised", "went on"]


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("answered", [False, True])
def test_a_request_fails_where_it_is_awaited(answered: bool):
    log: list[str] = []
    api = SimpleNamespace(get=lambda: Request(log))

    async def target() -> object:
        got = await asyncio.gather(api.get(), api.get(), return_exceptions=True)
        return [repr(each) for each in got]

    boundary = Boundary(api, "get", failures=[refused(answered=answered)])
    runs = [
        (case.result, len(log)) for case in cases(target, [boundary], before=log.clear)
    ]

    sent = 2 if answered else 1
    assert runs == [
        (["'real'", "'real'"], 2),
        (["Refused()", "'real'"], sent),
        (["'real'", "Refused()"], sent),
    ]


@pytest.mark.parametrize("answered", [False, True])
def test_a_future_whose_answer_is_lost_is_still_a_future(answered: bool):
    async def target() -> object:
        try:
            given = api.start()
        except Refused:
            return "refused as it is called"
        done: list[bool] = []
        given.add_done_callback(lambda future: done.append(future.done()))
        (got,) = await asyncio.gather(given, return_exceptions=True)
        await asyncio.sleep(0)
        return repr(got), done

    def start() -> asyncio.Future[str]:
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        future.set_result("real")
        return future

    api = SimpleNamespace(start=start)
    boundary = Boundary(api, "start", failures=[refused(answered=answered)])

    assert [case.result for case in cases(target, [boundary])] == [
        ("'real'", [True]),
        # The work of a future starts with the call, which so can fail itself.
        ("Refused()", [True]) if answered else "refused as it is called",
    ]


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
