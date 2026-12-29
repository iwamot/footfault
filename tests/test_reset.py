"""`reset` puts back what a run changed, in the same objects, and says so when
it is given what it cannot put back."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import io
import itertools
import logging
import queue
import threading
from collections import Counter, OrderedDict, UserDict, defaultdict, deque
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, run
from footfault._reset import _has_attributes, _slots, resetting
from footfault._runs import _is_code


def remembered(*things: object) -> Callable[[], None]:
    """What `run` calls ahead of each run for its `reset`."""
    [put_back] = resetting(things, _is_code)

    def back() -> None:
        put_back()

    return back


class Fake:
    """Holds one thing."""

    def __init__(self, held: object = None) -> None:
        self.held = held


class Ledger(dict[str, int]):
    """A dict that the code can only add to."""

    def clear(self) -> None:
        raise PermissionError

    def update(self, *_: object, **__: object) -> None:
        raise PermissionError


class Slotted:
    __slots__ = ("later", "seen")

    def __init__(self) -> None:
        self.seen: list[int] = [1]
        self.later: int


@dataclass(frozen=True, slots=True)
class Frozen:
    seen: list[int] = field(default_factory=lambda: [1])


class Replies:
    """An iterator that keeps where it is itself."""

    def __init__(self) -> None:
        self.at = 0

    def __iter__(self) -> Replies:
        return self

    def __next__(self) -> int:
        self.at += 1
        return self.at


def moved(kept: OrderedDict[str, int]) -> None:
    kept.move_to_end("a")
    kept["b"] = 9


def reopened(slotted: Slotted) -> None:
    slotted.seen = []
    slotted.later = 1


def got(waiting: asyncio.Queue[int]) -> None:
    async def get() -> None:
        # Waits first, which ties the queue to the loop of this run.
        task = asyncio.create_task(waiting.get())
        await asyncio.sleep(0)
        waiting.put_nowait(1)
        await task
        waiting.put_nowait(2)

    asyncio.run(get())


def full_queue() -> queue.Queue[int]:
    made: queue.Queue[int] = queue.Queue()
    made.put(1)
    return made


@pytest.mark.parametrize(
    ("make", "change", "look"),
    [
        (lambda: [1, [2]], lambda x: (x[1].append(3), x.append(4)), list),
        (lambda: {"a": {"b": [1]}}, lambda x: x["a"]["b"].clear(), dict),
        (lambda: {"a": 1}, lambda x: x.update(b=2), dict),
        (lambda: {1, 2}, lambda x: (x.add(3), x.discard(1)), set),
        (lambda: deque([1, 2], maxlen=2), lambda x: x.append(3), repr),
        (lambda: deque([[1]]), lambda x: x[0].append(2), repr),
        (lambda: bytearray(b"ab"), lambda x: x.extend(b"c"), bytes),
        (lambda: defaultdict(list, a=[1]), lambda x: x["b"].append(1), repr),
        (lambda: Counter("aab"), lambda x: x.update("b"), repr),
        (lambda: OrderedDict(a=1, b=2), moved, repr),
        (
            lambda: Ledger({"a": 1}),
            lambda x: x.__setitem__("b", 2),
            dict,
        ),
        (lambda: Fake(False), lambda x: setattr(x, "held", True), vars),
        (lambda: Fake(), lambda x: setattr(x, "added", 1), vars),
        (lambda: Fake(1), lambda x: delattr(x, "held"), vars),
        (Slotted, reopened, lambda x: (x.seen, hasattr(x, "later"))),
        (Frozen, lambda x: x.seen.append(2), repr),
        (Replies, next, vars),
        (lambda: SimpleNamespace(a=[1]), lambda x: x.a.append(2), repr),
        (lambda: UserDict(a=1), lambda x: x.clear(), repr),
        (full_queue, lambda x: x.get(), lambda x: (x.qsize(), x.unfinished_tasks)),
        (asyncio.Queue, got, lambda x: x.qsize()),
        (threading.Event, lambda x: x.set(), lambda x: x.is_set()),
    ],
)
def test_what_a_run_changes_is_put_back_each_time(
    make: Callable[[], object],
    change: Callable[[object], object],
    look: Callable[[object], object],
):
    for thing, inner in (
        (made := make(), made),
        (Fake(made := make()), made),
        ({"in": (0, [Fake(made := make())])}, made),
    ):
        first = copy.deepcopy(look(inner))
        put_back = remembered(thing)
        for _ in range(3):
            change(inner)
            assert look(inner) != first
            put_back()
            assert look(inner) == first


def test_every_object_stays_the_one_it_is():
    inner = Fake([1])
    fake = Fake({"a": inner})
    held, listed = fake.held, inner.held
    put_back = remembered(fake)

    fake.held = {"a": Fake([2])}
    inner.held = None
    put_back()

    assert fake.held is held
    assert fake.held == {"a": inner}
    assert inner.held is listed
    assert listed == [1]


def test_what_refers_to_itself_is_put_back():
    fake = Fake([])
    assert isinstance(fake.held, list)
    fake.held.append(fake)
    put_back = remembered(fake)

    fake.held.clear()
    put_back()

    assert fake.held == [fake]


@dataclass(unsafe_hash=True)
class Key:
    name: str


@pytest.mark.parametrize("made_of", [set, dict.fromkeys, OrderedDict.fromkeys])
def test_an_object_that_others_are_found_by_is_put_back(
    made_of: Callable[[list[Key]], Collection[Key]],
):
    key = Key("a")
    keys = made_of([key])
    put_back = remembered(keys)

    key.name = "b"
    put_back()

    assert Key("a") in keys


def test_a_class_that_a_fake_holds_is_left_as_it_is():
    class Kind(type):
        """A class of classes, which makes those of the code under test."""

    class Model(metaclass=Kind):
        used = 0

    put_back = remembered(Fake(Model))

    Model.used = 1
    put_back()

    assert Model.used == 1


def test_a_fake_typed_in_at_a_prompt_is_put_back():
    typed = type("Typed", (), {"__module__": "of_no_file"})()
    put_back = remembered(Fake(typed))

    vars(typed)["added"] = 1
    put_back()

    assert vars(typed) == {}


def test_what_a_library_or_python_keeps_is_left_alone_unless_given(
    monkeypatch: pytest.MonkeyPatch,
):
    logger = logging.getLogger("a.fake.logs.to")
    monkeypatch.setattr(logger, "level", logging.INFO)
    # pytest's own class is one of a library.
    outcome = pytest.CallInfo.from_call(lambda: 1, "call")

    of_the_fake = remembered(Fake([logger, outcome]))
    itself = remembered(logger, outcome)
    logger.level = logging.ERROR
    outcome.duration = -1

    of_the_fake()
    assert (logger.level, outcome.duration) == (logging.ERROR, -1)
    itself()
    assert logger.level == logging.INFO
    assert outcome.duration >= 0


@functools.lru_cache
def cached() -> int:
    return 1


@pytest.mark.parametrize(
    ("thing", "named"),
    [
        ("text", "A str"),
        (0, "A int"),
        (None, "A NoneType"),
        ((1, 2), "A tuple"),
        (Fake, "Fake"),
        (logging, "logging"),
        (cached, "cached"),
    ],
)
def test_what_holds_nothing_to_put_back_is_refused(thing: object, named: str):
    with pytest.raises(TypeError) as raised:
        run(lambda: None, [], reset=[[], thing])

    assert str(raised.value).startswith(f"{named} holds nothing that can be put back.")


async def answers():
    yield 1


@pytest.mark.parametrize(
    "gone",
    [
        iter([1]),
        itertools.count(),
        (each for each in "ab"),
        answers(),
        io.StringIO("a"),
    ],
    ids=lambda gone: type(gone).__name__,
)
def test_what_cannot_go_back_is_refused_by_where_it_is(gone: object):
    fake = Fake({"next": [gone]})

    with pytest.raises(TypeError) as raised:
        run(lambda: None, [], reset=[[], fake])

    assert str(raised.value).startswith(
        f"Fake.held is a {type(gone).__name__}, which cannot go back to where it was."
    )


def test_each_run_starts_from_the_same_state():
    class Shop(Fake):
        def create(self, name: str) -> None:
            assert isinstance(self.held, list)
            self.held.append(name)

    shop = Shop(["first"])
    started: list[list[str]] = []

    def order() -> None:
        assert isinstance(shop.held, list)
        started.append(list(shop.held))
        for name in ("tea", "milk"):
            try:
                shop.create(name)
            except OSError:
                shop.held = ["gave up"]

    left = [
        copy.copy(shop.held)
        for _ in run(
            order,
            [Patch(shop.create, failures=[Failure(OSError)])],
            reset=[shop],
        )
    ]

    assert started == [["first"]] * 4
    assert left == [
        ["first", "tea", "milk"],
        ["gave up", "milk"],
        ["gave up"],
        ["gave up"],
    ]


def test_what_is_reset_is_as_it_was_when_the_runs_were_asked_for():
    api = SimpleNamespace(send=lambda: None)
    fake = Fake(["given"])
    asked = [Patch(api.send, failures=[Failure(OSError)])]
    seen: list[object] = []

    def target() -> None:
        with contextlib.suppress(OSError):
            api.send()

    results = run(
        target, asked, reset=[fake, lambda: seen.append(copy.copy(fake.held))]
    )
    fake.held = ["changed since"]
    for _ in results:
        fake.held = ["left by a run"]

    assert seen == [["given"]] * 2


class Called(Fake):
    """A fake of a function, which holds what it was called with."""

    def __call__(self) -> None:
        self.held = "called"


def test_a_function_is_called_and_the_rest_put_back_in_the_order_given():
    log: list[str] = []
    fake = Fake("given")
    called = Called("given")
    api = SimpleNamespace(send=lambda: None)

    def note(text: str = "function") -> None:
        log.append(f"{text}: {fake.held}, {called.held}")

    def change() -> None:
        fake.held = called.held = "changed"

    results = run(
        lambda: api.send(),
        [Patch(api.send)],
        reset=[
            note,
            fake,
            called,
            functools.partial(note, "partial"),
            change,
            fake,
            note,
        ],
    )
    fake.held = called.held = "left"
    list(results)

    assert log == [
        "function: left, left",
        "partial: given, given",
        "function: given, changed",
    ]


def untyped(made: Callable[..., object]) -> Callable[..., object]:
    """As code that is not type-checked can call it."""
    return made


@pytest.mark.parametrize("given", [Fake(), {"a": 1}, "ab", None])
def test_what_to_reset_is_told_to_be_given_in_a_list(given: object):
    with pytest.raises(TypeError, match=r"as `reset=\[bucket\]` does, and not "):
        untyped(run)(lambda: None, [], reset=given)


def test_the_slots_of_an_object_are_those_of_its_class_and_of_every_class_above():
    # What a class says of its slots, and the names that gives it.
    ways: list[tuple[dict[str, object], list[str]]] = [
        ({}, []),
        ({"__slots__": ()}, []),
        ({"__slots__": ("a",)}, ["a"]),
        ({"__slots__": ("b", "c")}, ["b", "c"]),
        ({"__slots__": "whole"}, ["whole"]),
    ]
    for depth in range(4):
        for chain in itertools.product(ways, repeat=depth):
            kind: type = object
            for nth, (way, _) in enumerate(chain):
                kind = type(f"Kind{nth}", (kind,), dict(way))
            thing = kind()

            found = _slots(thing)

            expected = Counter(name for _, names in chain for name in names)
            assert Counter(slot.__name__ for slot in found) == expected
            for slot in found:
                slot.__set__(thing, 1)
                assert slot.__get__(thing) == 1
            # A class that names no slots gives its objects a `__dict__`.
            has = bool(expected) or any(not way for way, _ in chain)
            assert _has_attributes(thing) is has


def test_what_python_makes_without_attributes_has_none():
    for thing in (None, 1, "a", b"a", (), [], {}, set(), object()):
        assert _slots(thing) == []
        assert not _has_attributes(thing)
