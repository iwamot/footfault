"""A function that is not async but gives what an async one does fails as the
async one does, whatever the code does with what it is given."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import re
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

from footfault import Call, Failure, Patch, run


def step_of(call: Call) -> int | None:
    """Which step of a stream a call is, as its text says."""
    said = re.search(r" step (\d+)$", str(call))
    return None if said is None else int(said[1])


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


def bad() -> Failure:
    return Failure("bad", label="bad")


def refused() -> Failure:
    return Failure(Refused)


def unnamed(shown: object) -> str:
    """The text, without what holds a call, which is another where it is wrapped."""
    return re.sub(r"(SimpleNamespace\.|Service\._)", "", str(shown))


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("make", [refused, bad])
@pytest.mark.parametrize(
    "use", [apart, together, as_tasks, retried, read_twice, left_early, every]
)
def test_a_function_that_gives_a_coroutine_or_a_stream_fails_as_an_async_one(
    use: Callable[[SimpleNamespace], Coroutine[object, object, object]],
    make: Callable[[], Failure],
):
    def runs(wrap: Callable[[Callable[..., object]], object]) -> list[object]:
        service = Service(wrap)
        failure = make()
        patches = [
            Patch(getattr(service.api, name), failures=[failure])
            for name in ("send", "read", "note")
        ]
        return [
            (
                unnamed(result),
                result.return_value,
                [
                    (unnamed(call), call.args, call.failure is None)
                    for call in result.calls()
                ],
                list(service.reached),
            )
            for result in run(
                lambda: use(service.api),
                patches,
                reset=[service.reached.clear],
            )
        ]

    assert runs(wrapped) == runs(as_it_is)


def test_a_function_that_makes_calls_before_it_gives_a_stream_fails_at_each_step():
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

    patches = [
        Patch(getattr(api, name), failures=[Failure(Refused)])
        for name in ("read_signed", "sign")
    ]

    runs = [(str(result), result.return_value) for result in run(target, patches)]

    # What `read_signed` calls itself is not of the code.
    named = "to SimpleNamespace.read_signed() step {0} failing with Refused()"
    assert runs == [
        ("no call failing", [0, 1]),
        *((f"call #{n} " + named.format(n), "refused") for n in range(3)),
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
    ("way", "done"),
    [("await", ["sent"]), ("task", ["sent"]), ("enter", ["sent", "closed"])],
)
@pytest.mark.parametrize(
    ("make", "gives"), [(refused, "refused"), (bad, "bad")], ids=["raises", "returns"]
)
def test_a_request_fails_unsent_however_the_code_waits_for_it(
    way: str, done: list[str], make: Callable[[], Failure], gives: str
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

    patch = Patch(api.get, failures=[make()])
    runs = [
        (result.return_value, list(log))
        for result in run(target, [patch], reset=[log.clear])
    ]

    assert runs == [("real", done), (gives, [])]


def test_a_request_that_hangs_can_be_cancelled():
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

    async def hang() -> None:
        await asyncio.Event().wait()

    runs: list[object] = []
    patch = Patch(api.get, failures=[Failure(hang, label="hangs")])
    for result in run(cancelling, [patch]):
        runs.append(result.return_value)

    assert runs == ["real", asyncio.CancelledError]
    assert log == ["sent"]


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


@pytest.mark.parametrize("held", HELD)
def test_each_step_of_a_generator_fails_on_its_own(held: str):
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

    patch = Patch(lines.api.lines, failures=[refused()])
    runs = [
        (result.return_value, [step_of(call) for call in result.calls()], lines.log[-1])
        for result in run(one_by_one, [patch], reset=[lines.log.clear])
    ]

    assert runs == [
        (["a", "b", "whole"], [0, 1, 2], "closed"),
        (["refused"], [0], "closed"),
        (["a", "refused"], [0, 1], "closed"),
        (["a", "b", "refused"], [0, 1, 2], "closed"),
    ]
    assert "refused as it is called" not in [
        result.return_value for result in run(target, [patch])
    ]


def test_a_generator_gives_what_a_failure_returns():
    lines = Lines("decorated")
    patch = Patch(lines.api.lines, failures=[bad()])

    def target() -> object:
        return [list(lines.api.lines()) for _ in range(2)]

    runs = [result.return_value for result in run(target, [patch])]

    later = ["a", "b"]
    assert runs[:4] == [
        [["a", "b"], ["a", "b"]],
        [["bad", "b"], later],
        [["a", "bad"], later],
        [["a", "b", "bad"], later],
    ]


@pytest.mark.parametrize("held", ["function", "decorated"])
def test_a_generator_gets_what_the_code_sends_it(held: str):
    lines = Lines(held)

    def target() -> object:
        given = lines.api.lines()
        return [next(given), given.send("sent"), next(given, "ended")]

    (result,) = run(target, [Patch(lines.api.lines)])

    assert result.return_value == ["a", "b", "ended"]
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

    (result,) = run(target, [Patch(lines.api.lines, fake=lambda: "ab")])
    (later,) = run(reading, [Patch(api.read, fake=Plain)])
    assert result.return_value == later.return_value == ["a", "b"]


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

    (result,) = run(target, [Patch(api.count)])

    assert (result.return_value, next(kept[0], "ended")) == ("a", "ended")
    (call,) = result.calls()
    assert (call.args, call.kwargs, step_of(call)) == (("a",), {"end": "b"}, 0)


def test_a_coroutine_written_as_a_generator_fails_where_it_is_awaited():
    @types.coroutine
    def old() -> Generator[object, None, str]:
        yield from asyncio.sleep(0).__await__()
        return "real"

    api = SimpleNamespace(old=wrapped(old))

    async def target() -> object:
        return await api.old()

    (result,) = run(target, [Patch(api.old)])

    assert (result.return_value, [step_of(call) for call in result.calls()]) == (
        "real",
        [None],
    )


def test_an_async_generator_gets_what_the_code_sends_it():
    log: list[object] = []

    async def read() -> AsyncGenerator[str, object]:
        log.append((yield "a"))
        yield "b"

    api = SimpleNamespace(read=read)

    async def target() -> object:
        given = api.read()
        return [await anext(given), await given.asend("sent")]

    (result,) = run(target, [Patch(api.read)])

    assert (result.return_value, log) == (["a", "b"], ["sent"])


@pytest.mark.parametrize("held", HELD)
def test_a_generator_left_early_closes_its_answer(held: str):
    lines = Lines(held)

    def target() -> object:
        given = lines.api.lines()
        first = next(given)
        given.close()
        return first, list(lines.log)

    (result,) = run(target, [Patch(lines.api.lines)])

    assert result.return_value == ("a", ["closed"])


def test_an_answer_for_a_generator_is_any_iterable():
    lines = Lines("function")

    def target() -> list[str]:
        return list(lines.api.lines())

    (result,) = run(target, [Patch(lines.api.lines, fake=lambda: ["c"])])
    assert result.return_value == ["c"]
    with pytest.raises(TypeError, match="the generator Lines._lines gave is not"):
        next(run(target, [Patch(lines.api.lines, fake=lambda: None)]))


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
@pytest.mark.parametrize("how", ["raises", "returns", "returns one to enter"])
def test_what_is_entered_later_fails_as_it_is_entered(how: str, name: str):
    connecting = Connecting()
    log = connecting.log
    lend = lent if name == "connect" else lent_async
    failure = {
        "raises": refused,
        "returns": bad,
        "returns one to enter": lambda: Failure(lambda: lend(log), label="lent"),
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

    patch = Patch(getattr(connecting.api, name), failures=[failure])
    runs = [
        (result.return_value, list(log))
        for result in run(target, [patch], reset=[log.clear])
    ]

    real = ["opened", "closed"]
    assert runs == [
        (["real", "real"], real * 2),
        ([fails, "real"], leaves + real),
        (["real", fails], real + leaves),
        ([fails, fails], leaves * 2),
    ]


def test_what_is_entered_in_place_of_an_answer_can_keep_an_exception_in():
    connecting = Connecting()
    instead = Failure(contextlib.suppress(KeyError), label="quiet")

    def target() -> str:
        with connecting.api.connect():
            raise KeyError
        return "went on"

    runs = run(target, [Patch(connecting.api.connect, failures=[instead])])

    with pytest.raises(KeyError):
        next(runs)

    def keeping() -> str:
        try:
            return target()
        except KeyError:
            return "raised"

    runs = run(keeping, [Patch(connecting.api.connect, failures=[instead])])
    assert [result.return_value for result in runs] == ["raised", "went on"]


@pytest.mark.filterwarnings("error")
def test_a_request_fails_where_it_is_awaited():
    log: list[str] = []
    api = SimpleNamespace(get=lambda: Request(log))

    async def target() -> object:
        got = await asyncio.gather(api.get(), api.get(), return_exceptions=True)
        return [repr(each) for each in got]

    patch = Patch(api.get, failures=[refused()])
    runs = [
        (result.return_value, len(log))
        for result in run(target, [patch], reset=[log.clear])
    ]

    assert runs == [
        (["'real'", "'real'"], 2),
        (["Refused()", "'real'"], 1),
        (["'real'", "Refused()"], 1),
        (["Refused()", "Refused()"], 0),
    ]


def test_a_call_that_gives_a_future_fails_as_it_is_called():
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
    patch = Patch(api.start, failures=[refused()])

    assert [result.return_value for result in run(target, [patch])] == [
        ("'real'", [True]),
        # The work of a future starts with the call.
        "refused as it is called",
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

    (result,) = run(lambda: copied(counter).add().count, [Patch(Counter.add)])

    assert (result.return_value, len(result.calls()), counter.count) == (1, 1, 0)
