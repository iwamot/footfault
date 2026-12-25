"""Replacing a call changes nothing but where it fails.

What Python itself does with a call that is not replaced is what each test
expects, for every way of holding a call and of reaching it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import itertools
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from datetime import UTC, datetime
from types import ModuleType
from typing import ClassVar, Self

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
    (Base, "of_metaclass", Derived, ("abc",)),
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


# Read by name, as code that is given any call reads it.
READS = ("__name__", "__qualname__", "__module__", "__doc__", "__self__")


def reading(call: Callable[..., object], reached: object) -> list[object]:
    """What code that reads a call, rather than calls it, finds. A stand-in is
    a function, so it has a name where some calls have none."""
    read: list[object] = []
    for look in (
        *(functools.partial(getattr, call, name) for name in READS),
        lambda: str(inspect.signature(call)),
        lambda: inspect.iscoroutinefunction(call),
    ):
        try:
            given = look()
            read.append("what it is reached from" if given is reached else given)
        except (AttributeError, TypeError, ValueError) as error:
            read.append(type(error))
    return read


def named(value: object) -> str:
    """The value in a test's ID: an instance by its type, as its own text can
    have its address, which differs from one process to the next."""
    if type(value).__repr__ is object.__repr__:
        return f"{type(value).__name__}()"
    return str(value)


@pytest.mark.parametrize(
    ("owner", "name", "reached", "args"),
    [
        *CALLS,
        *(
            (reached, name, reached, args)
            for _, name, reached, args in CALLS
            if not isinstance(reached, type)
        ),
    ],
    ids=named,
)
def test_a_replaced_call_reads_as_the_real_one(
    owner: object, name: str, reached: object, args: tuple[object, ...]
):
    def target() -> list[object]:
        read = reading(getattr(reached, name), reached)
        asyncio.run(outcome(getattr(reached, name), args))
        return read

    real = target()

    (happy,) = cases(target, [Boundary(owner, name)])

    assert [
        seen if isinstance(expected, type) else expected
        for seen, expected in zip(happy.result, real, strict=True)
    ] == happy.result
    assert all(
        seen == expected
        for seen, expected in zip(happy.result, real, strict=True)
        if not isinstance(expected, type)
    )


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
        (Base, "of_metaclass", Derived, ("a",), (Derived, "a")),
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


class Opened:
    """An answer that can be closed before anything is read from it."""

    closed = 0

    def __aiter__(self) -> AsyncIterator[str]:
        raise Refused

    async def aclose(self) -> None:
        self.closed += 1


def test_a_stream_closes_an_answer_that_gives_no_iterator():
    opened = Opened()
    base = Base()
    boundaries = [
        Boundary(base, "method"),
        Boundary(base, "streamed", answer=lambda: opened),
    ]

    async def target() -> int:
        base.method()
        with contextlib.suppress(Refused):
            await anext(base.streamed())
        return opened.closed

    assert [case.result for case in cases(target, boundaries)] == [1]


class Streams:
    """A call that is an object, read as a stream."""

    async def __call__(self) -> AsyncIterator[str]:
        yield "a"
        yield "b"


@pytest.mark.parametrize("wrapped", [0, 1, 2])
@pytest.mark.parametrize("held_by", ["class", "module"])
def test_each_step_of_a_stream_an_object_gives_fails_on_its_own(
    held_by: str, wrapped: int
):
    name = "events"
    owner: object = (
        type("Holder", (), {}) if held_by == "class" else ModuleType("outside")
    )
    events: Callable[[], object] = Streams()
    for _ in range(wrapped):
        events = functools.partial(events)
    setattr(owner, name, staticmethod(events) if held_by == "class" else events)

    async def target() -> list[str]:
        read: list[str] = []
        try:
            async for item in getattr(owner, name)():
                read.append(item)
        except Refused:
            read.append("refused")
        return read

    runs = cases(target, [Boundary(owner, name, failures=[raises(Refused)])])

    assert [case.result for case in runs] == [
        ["a", "b"],
        ["refused"],
        ["a", "refused"],
        ["a", "b", "refused"],
    ]


def test_code_calls_the_methods_of_a_call_that_is_replaced():
    @functools.cache
    def load(key: str) -> str:
        return key

    class Loader:
        """A call that is an object with methods of its own."""

        def __init__(self) -> None:
            self.forgot: list[str] = []

        def __call__(self) -> str:
            return "loaded"

        def forget(self, key: str) -> None:
            self.forgot.append(key)

        @classmethod
        def named(cls) -> str:
            return cls.__name__

    loader = Loader()
    outside = ModuleType("outside")
    vars(outside).update(load=load, loader=loader, Loader=Loader)
    boundaries = [Boundary(outside, name) for name in ("load", "loader", "Loader")]

    def target() -> list[object]:
        outside.load("a")
        outside.load.cache_clear()
        outside.loader.forget("a")
        return [
            load.cache_info().currsize,
            outside.loader(),
            outside.loader.named(),
            outside.Loader.named(),
        ]

    assert [case.result for case in cases(target, boundaries)] == [
        [0, "loaded", "Loader", "Loader"]
    ]
    assert loader.forgot == ["a"]


def test_a_stand_in_the_code_deletes_is_not_missed_as_the_run_ends():
    base = Base()

    def target() -> list[object]:
        first = base.method("a")
        del base.method
        return [first, base.method("a")]

    runs = list(cases(target, [Boundary(base, "method")]))

    assert runs[0].result == [("Base", ("a",))] * 2
    assert vars(base) == {}


class Proxy:
    """Passes everything on to what it wraps, as a proxy of a client does."""

    def __init__(self, wrapped: object) -> None:
        object.__setattr__(self, "wrapped", wrapped)

    def __getattr__(self, name: str) -> object:
        return getattr(vars(self)["wrapped"], name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(vars(self)["wrapped"], name, value)

    def __delattr__(self, name: str) -> None:
        delattr(vars(self)["wrapped"], name)


def test_a_call_replaced_through_a_proxy_is_put_back():
    base = Base()
    proxy = Proxy(base)

    def target() -> object:
        try:
            return base.method("a")
        except Refused:
            return "refused"

    runs = cases(target, [Boundary(proxy, "method", failures=[raises(Refused)])])

    assert [case.result for case in runs] == [("Base", ("a",)), "refused"]
    assert vars(base) == {}


def test_what_an_instance_keeps_under_the_name_of_its_property_is_left_there():
    client = Refusing("nothing")
    vars(client)["read"] = "mine"

    list(cases(lambda: client.read(), [Boundary(client, "read")]))

    assert client.read is client.real
    assert vars(client)["read"] == "mine"


class Made:
    def __init__(self, name: str) -> None:
        self.name = name


class Making:
    def __new__(cls, name: str) -> Self:
        made = object.__new__(cls)
        made.name = name
        return made

    name: str


def test_making_an_object_is_replaced_where_python_lets_it_be_put_back():
    def target(kind: type[Made | Making]) -> str:
        try:
            return kind("a").name
        except Refused:
            return "refused"

    for kind, name in ((Made, "__init__"), (Making, "__new__")):
        boundary = Boundary(kind, name, failures=[raises(Refused)])
        results = [case.result for case in cases(lambda k=kind: target(k), [boundary])]
        assert results == ["a", "refused"]
        assert target(kind) == "a"

    with pytest.raises(ValueError, match="Name `__init__` instead"):
        next(cases(lambda: target(Made), [Boundary(Made, "__new__")]))
    assert target(Made) == "a"


class OfMetaclass(type):
    """Keeps a call for each of its classes, set as a property is."""

    kept: ClassVar[dict[type, Callable[[], str]]] = {}

    @property
    def read(cls) -> Callable[[], str]:
        return cls.kept[cls]

    @read.setter
    def read(cls, read: Callable[[], str]) -> None:
        cls.kept[cls] = read


def test_a_call_a_class_keeps_by_a_property_of_its_metaclass_is_put_back():
    kept = OfMetaclass("Kept", (), {})
    kept.read = held = lambda: "real"

    def target() -> str:
        try:
            return kept.read()
        except Refused:
            return "refused"

    runs = cases(target, [Boundary(kept, "read", failures=[raises(Refused)])])

    assert [case.result for case in runs] == ["real", "refused"]
    assert kept.read is held


@pytest.mark.parametrize(
    "escaping",
    [asyncio.CancelledError, SystemExit, KeyboardInterrupt, pytest.fail.Exception],
)
def test_what_ends_the_program_or_a_task_names_the_case_it_escaped_from(
    escaping: type[BaseException],
):
    base = Base()
    runs = cases(
        lambda: base.method(),
        [Boundary(base, "method", failures=[raises(escaping)])],
    )
    next(runs)

    with pytest.raises(escaping) as escaped:
        next(runs)

    said, made, _ = escaped.value.__notes__
    assert said == f"footfault: call #0 to Base.method() failing with {escaping()!r}"
    assert made.startswith("footfault: call #0 was made at ")


class Lending:
    """Gives, as a call of its own, a method of what it wraps."""

    def __init__(self, lent: Base) -> None:
        self.lent = lent.method

    @property
    def read(self) -> Callable[..., object]:
        return self.lent

    @read.setter
    def read(self, read: Callable[..., object]) -> None:
        self.lent = read


def test_a_method_a_property_gives_is_recorded_with_the_instance_it_is_read_from():
    lending = Lending(Base())

    (run,) = cases(lambda: lending.read("a"), [Boundary(Lending, "read")])

    assert run.result == ("Base", ("a",))
    assert run.calls[0].args == (lending, "a")


@pytest.mark.parametrize("instance_first", [True, False])
def test_a_method_a_property_gives_is_called_once_where_two_boundaries_reach_it(
    instance_first: bool,
):
    lending = Lending(Base())
    held = lending.read
    wide, near = Boundary(Lending, "read"), Boundary(lending, "read")
    boundaries = [near, wide] if instance_first else [wide, near]

    (run,) = cases(lambda: lending.read("a"), boundaries)

    assert run.result == ("Base", ("a",))
    assert [call.boundary for call in run.calls] == [near]
    assert lending.read is held


def test_a_method_written_in_c_is_bound_as_the_real_one():
    text = Text("a")

    def target() -> list[object]:
        text.upper()
        same = text.upper == text.upper
        return [same, getattr(text.upper, "__self__", None) is text]

    real = target()

    assert [case.result for case in cases(target, [Boundary(Text, "upper")])] == [real]


class Remembering:
    @functools.cached_property
    def read(self) -> Callable[[], str]:
        return lambda: "real"


def test_a_call_a_cached_property_has_not_given_cannot_be_deleted():
    def target() -> list[object]:
        remembering = Remembering()
        remembering.read()
        del remembering.read
        with pytest.raises(AttributeError, match="read"):
            del remembering.read
        return [remembering.read()]

    runs = cases(target, [Boundary(Remembering, "read")])

    assert [(case.result, len(case.calls)) for case in runs] == [(["real"], 2)]


class KeepsAll(type):
    """Does not let its classes go of what they were given."""

    def __delattr__(cls, name: str) -> None:
        raise AttributeError(f"{name} is kept")


class Kept(metaclass=KeepsAll):
    def method(self) -> str:
        return "real"


class StillKept(Kept):
    pass


def test_a_call_that_cannot_be_put_back_says_so():
    with pytest.raises(AttributeError, match="method is kept"):
        next(cases(lambda: StillKept().method(), [Boundary(StillKept, "method")]))


class Watched:
    """A call that is an object, and counts how often its state is read."""

    asked = 0

    def __call__(self) -> str:
        return "real"

    @property
    def state(self) -> str:
        self.asked += 1
        return "open"


def test_replacing_a_call_that_is_an_object_does_not_read_its_properties():
    watched = Watched()
    outside = ModuleType("outside")
    vars(outside)["read"] = watched

    list(cases(lambda: outside.read(), [Boundary(outside, "read")]))

    assert watched.asked == 0
