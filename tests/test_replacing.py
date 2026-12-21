"""Replacing a call changes nothing but where it fails.

What Python itself does with a call that is not replaced is what each test
expects, for every way of holding a call and of reaching it.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import itertools
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from datetime import UTC, datetime

import pytest

from footfault import Boundary, Failure, cases, raises


class Refused(Exception):
    pass


class Said:
    """A call that is an object."""

    def __call__(self, *args: object) -> object:
        return ("said", args)


class SaidLater:
    """A call that is an object, awaited like a function."""

    async def __call__(self, *args: object) -> object:
        return ("said later", args)


class Given:
    """A descriptor that gives a call made for where it is reached from."""

    def __get__(self, instance: object, owner: type) -> Callable[..., object]:
        reached = (None if instance is None else type(instance).__name__, owner)
        return lambda *args: (reached, args)


class Meta(type):
    def of_metaclass(cls, *args: object) -> object:
        return (cls.__name__, args)


class Base(metaclass=Meta):
    """Holds a call in every way a class can."""

    def method(self, *args: object) -> object:
        return (type(self).__name__, args)

    async def awaited(self, *args: object) -> object:
        return (type(self).__name__, args)

    async def streamed(self, *args: object) -> AsyncGenerator[object, None]:
        yield type(self).__name__
        yield args

    @classmethod
    def of_class(cls, *args: object) -> object:
        return (cls.__name__, args)

    @classmethod
    async def of_class_awaited(cls, *args: object) -> object:
        return (cls.__name__, args)

    @classmethod
    async def of_class_streamed(cls, *args: object) -> AsyncIterator[object]:
        yield cls.__name__
        yield args

    @staticmethod
    def static(*args: object) -> object:
        return args

    @staticmethod
    async def static_awaited(*args: object) -> object:
        return args

    @staticmethod
    async def static_streamed(*args: object) -> AsyncIterator[object]:
        yield args

    @functools.singledispatchmethod
    def by_type(self, given: object) -> object:
        return (type(self).__name__, "object")

    @by_type.register
    def _(self, given: str) -> object:
        return (type(self).__name__, "str")

    builtin = len
    kind = tuple
    held = Said()
    held_awaited = SaidLater()
    given = Given()
    cached = functools.lru_cache(lambda self, *args: (type(self).__name__, args))
    partial_method = functools.partialmethod(method, 1)
    partial_awaited = functools.partialmethod(awaited, 1)
    partial_of_class = functools.partialmethod(of_class, 1)
    partial_static = functools.partialmethod(static, 1)


class Derived(Base):
    pass


# Classes that inherit calls written in C.


class Table(dict[str, int]):
    pass


class DerivedTable(Table):
    pass


class Clock(datetime):
    pass


class DerivedClock(Clock):
    pass


class Text(str):
    pass


class DerivedText(Text):
    pass


CALLS = [
    *(
        (owner, name, reached, ("abc",))
        for owner, reached_from in (
            (Base, (Base, Derived, Base(), Derived())),
            (Derived, (Derived, Derived())),
        )
        for name in vars(Base)
        if not name.startswith("_")
        for reached in reached_from
        # Without an instance, the first is not a call that can be made, and
        # Python before 3.13 does not tell that the second is awaited.
        if name not in ("by_type", "partial_awaited") or not isinstance(reached, type)
    ),
    (Base, "of_metaclass", Base, ("abc",)),
    *(
        (owner, name, reached, args)
        for owner, name, args, reached_from in (
            (Table, "fromkeys", (["a"], 1), (Table, DerivedTable)),
            (Table, "fromkeys", (["a"], 1), (Table(), DerivedTable())),
            (Table, "__len__", (), (Table(a=1), DerivedTable())),
            (Clock, "fromtimestamp", (0, UTC), (Clock, DerivedClock)),
            (Clock, "fromtimestamp", (0, UTC), (Clock(2020, 1, 1),)),
            (Text, "maketrans", ("a", "b"), (Text, DerivedText, Text())),
            (Text, "upper", (), (Text("a"), DerivedText("b"))),
        )
        for reached in reached_from
    ),
]


async def outcome(call: Callable[..., object], args: tuple[object, ...]) -> object:
    """What a call gives, with its type, or when it fails."""
    step = "called"
    try:
        given = call(*args)
        if isinstance(given, AsyncIterator):
            step = "iterated"
            given = [item async for item in given]
        elif inspect.isawaitable(given):
            step = "awaited"
            given = await given
    except Refused:
        return f"refused where it is {step}"
    return (step, type(given), given)


@pytest.mark.parametrize(
    ("owner", "name", "reached", "args"),
    CALLS,
    ids=[
        f"{owner.__name__}.{name} from "
        + (reached.__name__ if isinstance(reached, type) else type(reached).__name__)
        + ("" if isinstance(reached, type) else "()")
        for owner, name, reached, _ in CALLS
    ],
)
def test_a_replaced_call_differs_from_the_real_one_only_where_it_fails(
    owner: type, name: str, reached: object, args: tuple[object, ...]
):
    def target() -> object:
        return asyncio.run(outcome(getattr(reached, name), args))

    held = vars(owner).get(name)
    real = target()
    assert isinstance(real, tuple)

    happy, *failed = cases(target, [Boundary(owner, name, failures=[raises(Refused)])])

    assert happy.result == real
    assert failed
    assert {case.result for case in failed} == {f"refused where it is {real[0]}"}
    assert vars(owner).get(name) is held
    assert target() == real


BASE, DERIVED = Base(), Derived()


@pytest.mark.parametrize(
    ("owner", "name", "reached", "args", "given"),
    [
        (Base, "method", BASE, ("a",), (BASE, "a")),
        (Base, "method", Base, (BASE, "a"), (BASE, "a")),
        (Base, "of_class", Derived, ("a",), (Derived, "a")),
        (Base, "of_class", DERIVED, ("a",), (Derived, "a")),
        (Base, "static", BASE, ("a",), ("a",)),
        (Base, "builtin", BASE, ("a",), ("a",)),
        (Base, "of_metaclass", Base, ("a",), ("a",)),
        (Table, "fromkeys", DerivedTable, ("a",), (DerivedTable, "a")),
        (Table, "fromkeys", DerivedTable(), ("a",), (DerivedTable, "a")),
        (BASE, "method", BASE, ("a",), ("a",)),
    ],
)
def test_a_call_is_recorded_and_answered_with_the_instance_or_class_it_is_made_on(
    owner: object,
    name: str,
    reached: object,
    args: tuple[object, ...],
    given: tuple[object, ...],
):
    def echo(*args: object) -> object:
        return args

    boundary = Boundary(owner, name, answer=echo, failures=[Failure("echo", echo)])

    for case in cases(lambda: getattr(reached, name)(*args), [boundary]):
        assert case.result == given
        assert case.calls[0].args == given


class Top:
    def read(self) -> str:
        return "top"

    @classmethod
    def name(cls) -> str:
        return cls.__name__


class Middle(Top):
    pass


class Bottom(Middle):
    def read(self) -> str:
        return f"bottom of {super().read()}"


@pytest.mark.parametrize("name", ["read", "name"])
def test_boundaries_that_reach_the_same_calls_may_be_given_in_any_order(name: str):
    instances = [Top(), Middle(), Bottom()]
    owners = [Top, Middle, Bottom, *instances]

    def target() -> list[str]:
        given = []
        for instance in instances:
            try:
                given.append(getattr(instance, name)())
            except Refused:
                given.append("refused")
        return given

    real = target()
    for chosen in itertools.chain.from_iterable(
        itertools.combinations(owners, size) for size in (1, 2, 3)
    ):
        boundaries = [Boundary(o, name, failures=[raises(Refused)]) for o in chosen]
        orders = [
            [
                (case.result, [call.boundary for call in case.calls], case.failed_calls)
                for case in cases(target, order)
            ]
            for order in itertools.permutations(boundaries)
        ]
        assert orders[0][0][0] == real, chosen
        assert all(order == orders[0] for order in orders), chosen


class Refusing:
    """Holds a call that can be set, and refuses some of what it is set to."""

    def __init__(self, refuses: str) -> None:
        self.refuses = refuses
        self.real = self.held = lambda: "real"

    @property
    def read(self) -> Callable[[], str]:
        return self.held

    @read.setter
    def read(self, read: Callable[[], str]) -> None:
        if self.refuses == "before it is set":
            raise ValueError(self.refuses)
        self.held = read
        if self.refuses == "once it is set" and read is not self.real:
            raise ValueError(self.refuses)
        if self.refuses == "even what it held":
            raise ValueError(self.refuses)


@pytest.mark.parametrize(
    "refuses", ["before it is set", "once it is set", "even what it held"]
)
@pytest.mark.parametrize(
    ("count", "refusing"), [(n, k) for n in (1, 2, 3) for k in range(n)]
)
def test_a_boundary_that_is_refused_leaves_every_call_as_it_was(
    refuses: str, count: int, refusing: int
):
    owners = [Refusing(refuses if i == refusing else "nothing") for i in range(count)]
    boundaries = [Boundary(owner, "read") for owner in owners]

    with pytest.raises(ValueError, match=refuses) as refused:
        next(cases(lambda: [owner.read() for owner in owners], boundaries))

    if refuses == "before it is set":
        # Nothing is there to put back, so nothing else is refused.
        assert refused.value.__context__ is None
    assert all(owner.read is owner.real for owner in owners)


class Feed:
    """An answer read through an iterator of its own; both are to be closed."""

    def __init__(self, closed: list[str], *, refuses: bool) -> None:
        self.closed = closed
        self.refuses = refuses

    def __aiter__(self) -> AsyncIterator[str]:
        return self.items()

    async def items(self) -> AsyncIterator[str]:
        try:
            yield "a"
        finally:
            self.closed.append("iterator")
            if self.refuses:
                raise Refused

    async def aclose(self) -> None:
        self.closed.append("answer")


@pytest.mark.parametrize("refuses", [False, True])
def test_a_stream_closes_an_answer_and_the_iterator_it_gave(refuses: bool):
    closed: list[str] = []

    async def target() -> list[str]:
        closed.clear()
        stream = Base().streamed()
        try:
            await anext(stream)
            await stream.aclose()
        except Refused:
            pass
        # Read here, since the loop closes what is left open as it ends.
        return list(closed)

    events = Boundary(
        Base,
        "streamed",
        answer=lambda self: Feed(closed, refuses=refuses),
        failures=[raises(Refused)],
    )

    results = [case.result for case in cases(target, [events])]

    assert results == [["iterator", "answer"]] * 2


class Reader:
    """An answer that is its own iterator, and counts how often it is closed."""

    closed = 0

    def __aiter__(self) -> AsyncIterator[str]:
        return self

    async def __anext__(self) -> str:
        return "a"

    async def aclose(self) -> None:
        self.closed += 1


def test_a_stream_closes_an_answer_that_is_its_own_iterator_once():
    reader = Reader()
    events = Boundary(Base, "streamed", answer=lambda self: reader, failures=[])

    async def target() -> int:
        stream = Base().streamed()
        await anext(stream)
        await stream.aclose()
        return reader.closed

    assert [case.result for case in cases(target, [events])] == [1]
