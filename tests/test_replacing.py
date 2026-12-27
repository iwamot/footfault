"""Replacing a call changes nothing but where it fails.

What Python itself does with a call that is not replaced is what each test
expects, for every way of holding a call and of reaching it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import importlib
import inspect
import itertools
import json.encoder
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import ClassVar, Self

import pytest

from footfault import Failure, Patch, run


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

    builtin = json.encoder.encode_basestring_ascii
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
            (Text, "upper", (), (Text("a"), DerivedText("b"))),
        )
        for reached in reached_from
    ),
]


# Made anew each time a class is asked for them, so a test gives what makes them.
MADE_ANEW = ("by_type", "given")


def call_of(owner: object, name: str) -> Callable[..., object]:
    """The call as a test gives it."""
    return vars(Base)[name] if name in MADE_ANEW else getattr(owner, name)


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

    happy, *failed = run(
        target,
        [Patch(call_of(owner, name), failures=[Failure(Refused)])],
    )

    assert happy.return_value == real
    assert failed
    assert {result.return_value for result in failed} == {
        f"refused where it is {real[0]}"
    }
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
            if not isinstance(reached, type) and name not in MADE_ANEW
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

    (happy,) = run(target, [Patch(call_of(owner, name))])

    assert [
        seen if isinstance(expected, type) else expected
        for seen, expected in zip(happy.return_value, real, strict=True)
    ] == happy.return_value
    assert all(
        seen == expected
        for seen, expected in zip(happy.return_value, real, strict=True)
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

    patch = Patch(
        getattr(owner, name),
        fake=echo,
        failures=[Failure(echo, label="echo")],
    )

    for result in run(lambda: getattr(reached, name)(*args), [patch]):
        assert result.return_value == given
        assert result.calls()[0].args == given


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
def test_patches_that_reach_the_same_calls_may_be_given_in_any_order(name: str):
    instances = [Top(), Middle(), Bottom()]
    # Where a class or an instance has the call of another, it is one call.
    calls: list[Callable[..., str]] = []
    for owner in (Top, Middle, Bottom, *instances):
        if (call := getattr(owner, name)) not in calls:
            calls.append(call)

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
        itertools.combinations(calls, size) for size in (1, 2, 3)
    ):
        patches = [Patch(call, failures=[Failure(Refused)]) for call in chosen]
        orders = [
            [
                (
                    result.return_value,
                    [call.function for call in result.calls()],
                    result.failed_calls(),
                )
                for result in run(target, order)
            ]
            for order in itertools.permutations(patches)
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


class RefusingToSet:
    """Has a method, and refuses some of what it is set to."""

    def __init__(self, refuses: str) -> None:
        vars(self)["refuses"] = refuses

    def read(self) -> str:
        return "real"

    def __setattr__(self, name: str, value: object) -> None:
        if vars(self)["refuses"] == "before it is set":
            raise ValueError(vars(self)["refuses"])
        super().__setattr__(name, value)
        if vars(self)["refuses"] == "once it is set":
            raise ValueError(vars(self)["refuses"])


@pytest.mark.parametrize("refuses", ["before it is set", "once it is set"])
@pytest.mark.parametrize(
    ("count", "refusing"), [(n, k) for n in (1, 2, 3) for k in range(n)]
)
def test_a_patch_that_is_refused_leaves_every_call_as_it_was(
    refuses: str, count: int, refusing: int
):
    owners = [
        RefusingToSet(refuses if i == refusing else "nothing") for i in range(count)
    ]
    patches = [Patch(owner.read) for owner in owners]

    with pytest.raises(ValueError, match=refuses) as refused:
        next(run(lambda: [owner.read() for owner in owners], patches))

    if refuses == "before it is set":
        # Nothing is there to put back, so nothing else is refused.
        assert refused.value.__context__ is None
    assert all("read" not in vars(owner) for owner in owners)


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

    events = Patch(
        Base.streamed,
        fake=lambda self: Feed(closed, refuses=refuses),
        failures=[Failure(Refused)],
    )

    results = [result.return_value for result in run(target, [events])]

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
    events = Patch(Base.streamed, fake=lambda self: reader, failures=[])

    async def target() -> int:
        stream = Base().streamed()
        await anext(stream)
        await stream.aclose()
        return reader.closed

    assert [result.return_value for result in run(target, [events])] == [1]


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
    patches = [
        Patch(base.method),
        Patch(base.streamed, fake=lambda: opened),
    ]

    async def target() -> int:
        base.method()
        with contextlib.suppress(Refused):
            await anext(base.streamed())
        return opened.closed

    assert [result.return_value for result in run(target, patches)] == [1]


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

    runs = run(
        target,
        [Patch(call_of(owner, name), failures=[Failure(Refused)])],
    )

    assert [result.return_value for result in runs] == [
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
    patches = [Patch(getattr(outside, name)) for name in ("load", "loader", "Loader")]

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

    assert [result.return_value for result in run(target, patches)] == [
        [0, "loaded", "Loader", "Loader"]
    ]
    assert loader.forgot == ["a"]


def test_a_stand_in_the_code_deletes_is_not_missed_as_the_run_ends():
    base = Base()

    def target() -> list[object]:
        first = base.method("a")
        del base.method
        return [first, base.method("a")]

    runs = list(run(target, [Patch(base.method)]))

    assert runs[0].return_value == [("Base", ("a",))] * 2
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
    proxy, name = Proxy(base), "method"

    def target() -> object:
        try:
            return base.method("a")
        except Refused:
            return "refused"

    runs = run(
        target,
        [Patch(getattr(proxy, name), failures=[Failure(Refused)])],
    )

    assert [result.return_value for result in runs] == [("Base", ("a",)), "refused"]
    assert vars(base) == {}


def test_what_an_instance_keeps_under_the_name_of_its_property_is_left_there():
    client = Refusing("nothing")
    vars(client)["read"] = "mine"

    list(run(lambda: client.read(), [Patch(client.read)]))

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
        patch = Patch(getattr(kind, name), failures=[Failure(Refused)])
        results = [
            result.return_value for result in run(lambda k=kind: target(k), [patch])
        ]
        assert results == ["a", "refused"]
        assert target(kind) == "a"

    with pytest.raises(ValueError, match="Give the `__init__` of the class"):
        next(run(lambda: target(Made), [Patch(Made.__new__)]))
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

    runs = run(target, [Patch(OfMetaclass.read, failures=[Failure(Refused)])])

    assert [result.return_value for result in runs] == ["real", "refused"]
    assert kept.read is held


@pytest.mark.parametrize(
    "escaping",
    [asyncio.CancelledError, SystemExit, KeyboardInterrupt, pytest.fail.Exception],
)
def test_what_ends_the_program_or_a_task_names_the_run_it_escaped_from(
    escaping: type[BaseException],
):
    base = Base()
    runs = run(
        lambda: base.method(),
        [Patch(base.method, failures=[Failure(escaping)])],
    )
    next(runs)

    with pytest.raises(escaping) as escaped:
        list(runs)

    said, made, *_ = escaped.value.__notes__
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

    (result,) = run(lambda: lending.read("a"), [Patch(Lending.read)])

    assert result.return_value == ("Base", ("a",))
    assert result.calls()[0].args == (lending, "a")


@pytest.mark.parametrize("instance_first", [True, False])
def test_a_method_a_property_gives_is_called_once_where_two_patches_reach_it(
    instance_first: bool,
):
    lending = Lending(Base())
    held = lending.read
    wide, near = Patch(Lending.read), Patch(lending.read)
    patches = [near, wide] if instance_first else [wide, near]

    (result,) = run(lambda: lending.read("a"), patches)

    assert result.return_value == ("Base", ("a",))
    assert [call.function for call in result.calls()] == [near.function]
    assert lending.read is held


def test_a_method_written_in_c_is_bound_as_the_real_one():
    text = Text("a")

    def target() -> list[object]:
        text.upper()
        same = text.upper == text.upper
        return [same, getattr(text.upper, "__self__", None) is text]

    real = target()

    assert [result.return_value for result in run(target, [Patch(Text.upper)])] == [
        real
    ]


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

    runs = run(target, [Patch(Remembering.read)])

    assert [(result.return_value, len(result.calls())) for result in runs] == [
        (["real"], 2)
    ]


class KeepsAll(type):
    """Does not let its classes go of what they were given."""

    def __delattr__(cls, name: str) -> None:
        raise AttributeError(f"{name} is kept")


class Kept(metaclass=KeepsAll):
    @classmethod
    def method(cls) -> str:
        return "real"


class StillKept(Kept):
    pass


def test_a_call_that_cannot_be_put_back_says_so():
    with pytest.raises(AttributeError, match="method is kept"):
        next(run(lambda: StillKept().method(), [Patch(StillKept.method)]))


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

    list(run(lambda: outside.read(), [Patch(outside.read)]))

    assert watched.asked == 0


class Api:
    """A service, whose methods are made in every way that makes one."""

    def request(self, kind: str) -> str:
        return kind

    get = functools.partialmethod(request, "get")
    also = request


class Keeps:
    """Keeps a call it was given, in its dict or in a slot."""

    def __init__(self, send: Callable[..., object]) -> None:
        self.send = send


class KeepsInSlot:
    __slots__ = ("send",)

    def __init__(self, send: Callable[..., object]) -> None:
        self.send = send


def sent(kind: str) -> str:
    return kind


API = Api()


def refusing(call: Callable[[], object]) -> object:
    try:
        return call()
    except Refused:
        return "refused"


@pytest.mark.parametrize("keeper", [Keeps, KeepsInSlot])
@pytest.mark.parametrize("call", [sent, API.request], ids=["function", "method"])
def test_a_call_is_replaced_in_an_instance_that_was_given_it(
    call: Callable[..., object], keeper: type[Keeps | KeepsInSlot]
):
    kept = keeper(call)
    patch = Patch(kept.send, failures=[Failure(Refused)])

    runs = list(run(lambda: refusing(lambda: kept.send("a")), [patch]))

    assert [result.return_value for result in runs] == ["a", "refused"]
    assert kept.send is call


def test_a_method_with_two_names_is_replaced_under_both():
    api = Api()

    def target() -> list[object]:
        return [refusing(lambda: api.request("a")), refusing(lambda: api.also("b"))]

    for call in (api.request, api.also, Api.request, Api.also):
        runs = list(run(target, [Patch(call, failures=[Failure(Refused)])]))
        assert [result.return_value for result in runs][1:3] == [
            ["refused", "b"],
            ["a", "refused"],
        ]
    assert vars(api) == {}


def test_a_partial_method_can_be_given_from_an_instance_or_its_class():
    api, other = Api(), Api()

    def target() -> list[object]:
        return [refusing(api.get), refusing(other.get)]

    of_one = run(target, [Patch(api.get, failures=[Failure(Refused)])])
    of_all = run(target, [Patch(Api.get, failures=[Failure(Refused)])])

    assert [result.return_value for result in of_one] == [
        ["get", "get"],
        ["refused", "get"],
    ]
    assert [result.return_value for result in of_all][1:3] == [
        ["refused", "get"],
        ["get", "refused"],
    ]


class MakesUp:
    """Has any attribute it is asked for, and keeps it where only it looks."""

    def __init__(self) -> None:
        self.children: dict[str, Callable[[], str]] = {}

    def __getattr__(self, name: str) -> Callable[[], str]:
        if name.startswith("__") or name == "children":
            raise AttributeError(name)
        return self.children.setdefault(name, lambda: f"made up {name}")


def test_a_call_that_is_made_up_as_it_is_asked_for_is_replaced():
    api = MakesUp()
    patch = Patch(api.send, failures=[Failure(Refused)])

    runs = run(lambda: refusing(lambda: api.send()), [patch])

    assert [result.return_value for result in runs] == ["made up send", "refused"]
    assert str(patch) == "MakesUp.send"
    assert api.send() == "made up send"


IMPORTING = """\
def fetch():
    from outside_of_it import send
    import inside_of_it
    return send(), inside_of_it.send()
"""


def test_every_module_that_imported_a_call_has_it_replaced_however_it_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.syspath_prepend(tmp_path)
    for name, text in {
        "outside_of_it": "def send():\n    return 'real'\n",
        "inside_of_it": "from outside_of_it import send\n",
        "code_of_it": IMPORTING,
        "renaming_it": "from outside_of_it import send as r\n",
    }.items():
        (tmp_path / f"{name}.py").write_text(text)
        monkeypatch.delitem(sys.modules, name, raising=False)
    outside, code, renaming = map(
        importlib.import_module, ("outside_of_it", "code_of_it", "renaming_it")
    )
    real = outside.send

    # The first run is the first to import `inside_of_it`.
    runs = list(
        run(
            lambda: refusing(lambda: (*code.fetch(), renaming.r())),
            [Patch(real, failures=[Failure(Refused)])],
        )
    )

    assert [result.return_value for result in runs] == [("real",) * 3, *["refused"] * 3]
    assert [len(result.calls()) for result in runs] == [3, 1, 2, 3]
    assert sys.modules["inside_of_it"].send is renaming.r is outside.send is real


class Files:
    """The outside of a program that builds, which a fake writes to as well."""

    def __init__(self) -> None:
        self.files: list[str] = []

    def write(self, name: str) -> None:
        self.files.append(name)


@pytest.mark.parametrize(
    "fake", ["function", "method", "partial", "async", "failure", "no answer"]
)
def test_what_a_fake_calls_itself_is_neither_recorded_nor_failed(fake: str):
    files = Files()

    async def answer_later(tell: Callable[[str], None]) -> None:
        files.write("by the fake")
        tell("built")

    class Faking:
        def answer(self, tell: Callable[[str], None]) -> None:
            files.write("by the fake")
            tell("built")

    async def run_later(tell: Callable[[str], None]) -> None:
        raise NotImplementedError

    written = Patch(files.write, failures=[Failure(Refused)])
    ways = {"async": run_later, "no answer": Faking().answer}
    api = SimpleNamespace(run=ways.get(fake, lambda tell: None))
    answers = {
        "function": lambda tell: (files.write("by the fake"), tell("built"))[0],
        "method": Faking().answer,
        "partial": functools.partial(
            lambda _, tell: (files.write("by the fake"), tell("built"))[0], None
        ),
        "async": answer_later,
        "failure": None,
        "no answer": None,
    }
    failures = (
        [Failure(lambda tell: files.write("by the fake"), label="half")]
        if fake == "failure"
        else []
    )
    running = Patch(api.run, fake=answers[fake], failures=failures)

    async def awaited() -> None:
        await api.run(lambda name: files.write(name))

    def target() -> object:
        files.files.clear()
        if fake == "async":
            return refusing(lambda: asyncio.run(awaited()))
        return refusing(lambda: api.run(lambda name: files.write(name)))

    runs = [
        (
            result.return_value,
            [call.args for call in result.calls(to=written)],
            [*files.files],
        )
        for result in run(target, [running, written], reset=[files.files.clear])
        if fake != "failure" or result.failed_calls()
    ]

    if fake == "failure":
        assert runs == [(None, [], ["by the fake"])]
    else:
        # What the code gave the fake to call is of the code.
        assert runs == [
            (None, [("built",)], ["by the fake", "built"]),
            ("refused", [("built",)], ["by the fake"]),
        ]


def test_an_answer_can_call_what_it_answers_for():
    patch = Patch(sent, fake=lambda kind: f"asked for {sent(kind)}")

    (result,) = run(lambda: sent("a"), [patch])

    assert result.return_value == "asked for a"
    assert len(result.calls()) == 1


@dataclasses.dataclass(frozen=True)
class Settings:
    send: Callable[[str], str]


@dataclasses.dataclass(frozen=True, slots=True)
class SettingsInSlots:
    send: Callable[[str], str]


@pytest.mark.parametrize("kind", [Settings, SettingsInSlots])
def test_a_call_a_frozen_dataclass_keeps_is_replaced(
    kind: type[Settings | SettingsInSlots],
):
    settings = kind(sent)

    runs = run(
        lambda: refusing(lambda: settings.send("a")),
        [Patch(sent, failures=[Failure(Refused)])],
    )

    assert [result.return_value for result in runs] == ["a", "refused"]
    assert settings.send is sent


def test_a_method_that_no_one_can_change_is_replaced_where_others_hold_it():
    log: list[str] = []
    api = SimpleNamespace(log=log.append)
    patch = Patch(api.log, failures=[Failure(Refused)])

    runs = run(lambda: refusing(lambda: api.log("a")), [patch], reset=[log.clear])

    assert [(result.return_value, [*log]) for result in runs] == [
        (None, ["a"]),
        ("refused", []),
    ]
    assert str(patch) == "SimpleNamespace.log"
