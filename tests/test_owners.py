"""
What replacing a call does besides replacing it.

Owners and calls here notice code of their own being run, or keep the call where
only they know. Each has to be as it was after the runs, however they end, and
the code under test has to get what it gets without footfault.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import inspect
import sqlite3
from collections.abc import Callable, Coroutine, Iterable, Mapping
from types import FunctionType, MethodType, SimpleNamespace

import pytest

from footfault import Failure, NoCallToFailError, Patch, run

READ = "read"


class Refused(Exception):
    pass


def real(*_: object) -> str:
    return "real"


class Client:
    def read(self) -> str:
        return "of the class"


class Items(dict[str, object]):
    """Keeps its attributes as items, and raises as for an item."""

    def __getattr__(self, name: str) -> object:
        return self[name]

    def __setattr__(self, name: str, value: object) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        del self[name]


class Proxy:
    """Passes everything on to what it stands for."""

    def __init__(self, wrapped: object) -> None:
        object.__setattr__(self, "wrapped", wrapped)

    def __getattr__(self, name: str) -> object:
        return getattr(vars(self)["wrapped"], name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(vars(self)["wrapped"], name, value)

    def __delattr__(self, name: str) -> None:
        delattr(vars(self)["wrapped"], name)


class MakesUp:
    """Has any attribute until it is deleted, as a mock has."""

    def __init__(self) -> None:
        self.deleted: list[str] = []

    def __getattr__(self, name: str) -> object:
        if name.startswith("__") or name in vars(self)["deleted"]:
            raise AttributeError(name)
        return real

    def __delattr__(self, name: str) -> None:
        self.deleted.append(name)


class Static:
    read = staticmethod(real)


class Slotted:
    __slots__ = ("read",)

    def __init__(self) -> None:
        self.read = real


class FilledLate:
    """Gives a call it does not hold yet, as one that is made late does."""

    __slots__ = ("read",)

    def __getattr__(self, name: str) -> object:
        if name != "read":
            raise AttributeError(name)
        return real


class Property:
    def __init__(self) -> None:
        self.kept: Callable[..., object] = real

    @property
    def read(self) -> Callable[..., object]:
        return self.kept

    @read.setter
    def read(self, read: Callable[..., object]) -> None:
        self.kept = read


class Cached:
    @functools.cached_property
    def read(self) -> Callable[..., object]:
        return lambda: "real"


class SetsThenRaises(Client):
    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        raise Refused


def with_its_own(client: Client) -> Client:
    vars(client)["read"] = real
    return client


def with_the_method_of_another() -> Client:
    client = Client()
    vars(client)["read"] = Client().read
    return client


def with_another_method() -> Client:
    client = Client()
    vars(client)["read"] = MethodType(real, client)
    return client


def with_the_c_method_of_another() -> Table:
    table = Table()
    vars(table)["read"] = Table().copy
    return table


def with_another_c_method() -> Table:
    table = Table()
    vars(table)["read"] = table.keys
    return table


def read_already(cached: Cached) -> Cached:
    assert callable(cached.read)
    return cached


# Each makes an owner, and what has to be the same before and after.
class Table(dict[str, object]):
    """Gives a method written in C, bound anew each time it is read."""

    read = dict.copy


class Sized(dict[str, object]):
    """Gives a slot of a type written in C, bound anew each time it is read."""

    read = dict.__len__


OWNERS: dict[str, Callable[[], tuple[object, Callable[[], object]]]] = {}


def owner(name: str, make: Callable[[], object]) -> None:
    def made() -> tuple[object, Callable[[], object]]:
        it = make()
        return it, lambda: dict(vars(it))

    OWNERS[name] = made


owner("an instance", Client)
owner("an instance with its own", lambda: with_its_own(Client()))
owner("an instance with the method of another", with_the_method_of_another)
owner("an instance with another method", with_another_method)
owner("a property", Property)
owner("a cached property", Cached)
owner("a cached property read already", lambda: read_already(Cached()))
owner("made up", MakesUp)
owner("a namespace", lambda: SimpleNamespace(read=real))
owner("set, then raises", SetsThenRaises)
owner("a method written in C", Table)
owner("a slot written in C", Sized)
owner("a method written in C of another", with_the_c_method_of_another)
owner("another method written in C", with_another_c_method)


def items() -> tuple[object, Callable[[], object]]:
    held = Items(read=real)
    return held, lambda: dict(held)


def slotted() -> tuple[object, Callable[[], object]]:
    held = Slotted()
    return held, lambda: held.read


def filled_late() -> tuple[object, Callable[[], object]]:
    held = FilledLate()

    def is_filled() -> bool:
        try:
            object.__getattribute__(held, "read")
        except AttributeError:
            return False
        return True

    return held, is_filled


OWNERS["items"] = items
OWNERS["a slot filled late"] = filled_late
OWNERS["a slot"] = slotted
# What only the owner itself can tell from the call it gives, a proxy hides.
for wrapped in sorted(OWNERS.keys() - {"a cached property", "made up"}):

    def proxied(wrapped: str = wrapped) -> tuple[object, Callable[[], object]]:
        it, state = OWNERS[wrapped]()
        return Proxy(it), state

    OWNERS[f"a proxy of {wrapped}"] = proxied

owner("a class", lambda: type("Holder", (Static,), {}))
owner("a class with its own", lambda: type("Holder", (), {"read": staticmethod(real)}))


@pytest.mark.parametrize("missing", ["", "before", "after"])
@pytest.mark.parametrize("name", OWNERS)
def test_an_owner_is_left_as_it_was_however_the_runs_end(name: str, missing: str):
    held, state = OWNERS[name]()
    patch = Patch(getattr(held, READ), failures=[Failure(Refused)])
    before = state()
    refusing = Patch(Frozen().read)
    patches = {
        "": [patch],
        "before": [refusing, patch],
        "after": [patch, refusing],
    }[missing]
    given: list[object] = []

    def target() -> None:
        read: Callable[[], object] = getattr(held, READ)
        try:
            given.append(read())
        except Refused:
            given.append("refused")

    try:
        list(run(target, patches))
    except (AttributeError, Refused) as error:
        assert given == []
        assert missing or "then raises" in name
        # It did take the stand-in, so naming the class would change nothing.
        notes = getattr(error, "__notes__", [])
        assert missing or not any("instead" in note for note in notes)
    else:
        fresh: Callable[[], object] = getattr(OWNERS[name]()[0], READ)
        assert given == [fresh(), "refused"]

    assert state() == before


class Asked:
    """Notes every attribute it is asked for, and has none of its own."""

    def __init__(self, asked: list[str]) -> None:
        self.asked = asked

    def __getattr__(self, name: str) -> object:
        vars(self)["asked"].append(name)
        raise KeyError(name)

    def __dir__(self) -> list[str]:
        raise Refused

    def __eq__(self, other: object) -> bool:
        raise Refused

    def __hash__(self) -> int:
        raise Refused

    def __bool__(self) -> bool:
        raise Refused

    def __repr__(self) -> str:
        raise Refused


class AskedCall(Asked):
    def __call__(self) -> str:
        return "real"


class AskedAwaited(Asked):
    async def __call__(self) -> str:
        return "real"


class AskedOwner(Asked):
    def read(self) -> str:
        return "real"


class ComparesNot(type):
    def __eq__(cls, other: object) -> bool:
        raise Refused

    __hash__ = type.__hash__


class Compared(metaclass=ComparesNot):
    def read(self) -> str:
        return "real"


class ComparedToo(Compared):
    pass


class CallsItself(AskedCall):
    """Says it is a function, as a mock made for one does."""

    @property
    def __class__(self) -> type:
        return FunctionType


def held_by_an_instance(call: object) -> tuple[object, object]:
    outside = SimpleNamespace(read=call)
    return outside, outside


def held_by_a_class(call: object) -> tuple[object, object]:
    holder = type("Holder", (), {"read": call})
    return holder, holder()


def owning_the_call() -> tuple[object, object]:
    owning = AskedOwner([])
    return owning, owning


# Each makes an owner, and what the code reads the call from.
PRICKLY: dict[str, Callable[[], tuple[object, object]]] = {
    "call of an instance": lambda: held_by_an_instance(AskedCall([])),
    "call of a class": lambda: held_by_a_class(AskedCall([])),
    "awaited call of an instance": lambda: held_by_an_instance(AskedAwaited([])),
    "awaited call of a class": lambda: held_by_a_class(AskedAwaited([])),
    "call that says it is a function": lambda: held_by_an_instance(CallsItself([])),
    "owner": owning_the_call,
    "class that does not compare": lambda: (ComparedToo, ComparedToo()),
}


@pytest.mark.parametrize("name", PRICKLY)
def test_code_that_calling_does_not_run_does_not_get_in_the_way(name: str):
    held, reached = PRICKLY[name]()
    patch = Patch(
        getattr(held, READ),
        failures=[
            Failure(Refused),
            Failure(real, label="odd"),
        ],
    )

    async def target() -> object:
        read: Callable[[], object] = getattr(reached, READ)
        try:
            given = read()
            return await given if inspect.isawaitable(given) else given
        except Refused:
            return "refused"

    runs = list(run(target, [patch]))

    assert [result.return_value for result in runs] == ["real", "refused", "real"]
    assert all(str(result) for result in runs)


class Made:
    """Notes when the call is made, as a client that connects then would."""

    def __init__(self, notes: list[str]) -> None:
        self.notes = notes

    @functools.cached_property
    def read(self) -> Callable[[], str]:
        self.notes.append("made")
        return lambda: "real"


def test_a_call_is_made_when_the_code_reads_it_where_the_class_is_the_owner():
    notes: list[str] = []

    def target() -> list[str]:
        notes[:] = ["started"]
        made = Made(notes)
        try:
            made.read()
            made.read()
        except Refused:
            notes.append("refused")
        return list(notes)

    patch = Patch(Made.read, failures=[Failure(Refused)])

    assert [result.return_value for result in run(target, [patch])] == [
        ["started", "made"],
        ["started", "made", "refused"],
        ["started", "made", "refused"],
    ]


def test_a_method_written_in_c_that_an_instance_holds_is_still_bound_to_it():
    table = type("Table", (dict,), {})(a=1)

    def target() -> tuple[object, ...]:
        get = table.get
        return (
            get("a"),
            get.__self__ is table,
            get.__name__,
            str(inspect.signature(get)),
            table.get == get,
        )

    (result,) = run(target, [Patch(table.get)])

    assert result.return_value == target()
    assert result.calls()[0].args == ("a",)


def test_a_call_with_no_annotations_does_not_show_those_of_its_stand_in():
    outside = SimpleNamespace(read=functools.partial(real))

    def target() -> Mapping[str, object]:
        outside.read()
        return inspect.get_annotations(outside.read)

    assert [result.return_value for result in run(target, [Patch(outside.read)])] == [
        {}
    ]


class Documented:
    """Reads it."""

    def __call__(self) -> str:
        return "real"


def test_a_call_that_is_an_object_shows_its_documentation():
    outside = SimpleNamespace(read=Documented())

    def target() -> str | None:
        outside.read()
        return inspect.getdoc(outside.read)

    (result,) = run(target, [Patch(outside.read)])

    assert result.return_value == "Reads it."


def test_a_class_whose_stand_in_the_code_deleted_is_left_without_it():
    holder = type("Holder", (dict,), {"get_all": dict.items})
    name = "items"

    def target() -> object:
        items: Callable[[object], Iterable[object]] = getattr(holder, name)
        given = items(holder(a=1))
        delattr(holder, name)
        return list(given)

    (result,) = run(target, [Patch(getattr(holder, name))])

    assert result.return_value == [("a", 1)]
    assert name not in vars(holder)


class Counted(Property):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    @property
    def read(self) -> Callable[..., object]:
        self.reads += 1
        return self.kept

    @read.setter
    def read(self, read: Callable[..., object]) -> None:
        self.kept = read


def test_a_property_of_an_instance_is_read_once_before_the_code_runs():
    counted = Counted()

    def target() -> int:
        reads = counted.reads
        counted.read()
        return reads

    (result,) = run(target, [Patch(counted.read)])

    assert result.return_value == 1


@dataclasses.dataclass(frozen=True)
class Frozen:
    def read(self) -> str:
        return "real"


def test_an_instance_that_refuses_the_stand_in_says_to_name_its_class():
    frozen = Frozen()

    with pytest.raises(dataclasses.FrozenInstanceError) as refused:
        next(run(frozen.read, [Patch(frozen.read)]))

    assert refused.value.__notes__ == [
        (
            "footfault: Frozen instances do not take a stand-in for read. Give"
            " `Frozen.read` instead."
        )
    ]
    by_class = run(lambda: frozen.read(), [Patch(Frozen.read)])
    assert [result.return_value for result in by_class] == ["real"]


class Connection(sqlite3.Connection):
    """A subclass made for the test, which Python lets the test change."""


def test_a_type_no_one_can_change_says_to_use_a_subclass():
    connection = sqlite3.connect(":memory:")
    patch = Patch(connection.execute)

    with pytest.raises((AttributeError, TypeError)) as refused:
        next(run(lambda: connection.execute("select 1"), [patch]))
    connection.close()

    assert refused.value.__notes__ == [
        (
            "footfault: Python lets no one change Connection, so execute cannot"
            " be replaced on it or its instances. Have the code under test use a"
            " subclass made for the test and give the method of that, or replace a"
            " call the code reaches it through, such as what makes it."
        )
    ]


def test_a_method_of_a_type_no_one_can_change_says_that_its_subclasses_have_it():
    connection = sqlite3.connect(":memory:")
    patch = Patch(sqlite3.Connection.execute)

    with pytest.raises(NoCallToFailError, match="is replaced on its subclasses alone"):
        next(run(lambda: connection.execute("select 1"), [patch]))
    connection.close()


def test_a_subclass_of_a_type_no_one_can_change_can_be_the_owner():
    connection = sqlite3.connect(":memory:", factory=Connection)
    failure = Failure(sqlite3.OperationalError)

    def target() -> object:
        try:
            return connection.execute("select 1").fetchone()
        except sqlite3.OperationalError:
            return "failed"

    runs = run(target, [Patch(Connection.execute, failures=[failure])])

    assert [result.return_value for result in runs] == [(1,), "failed"]
    assert "execute" not in vars(Connection)
    connection.close()


def test_a_coroutine_from_a_target_run_in_an_event_loop_is_refused():
    outside = SimpleNamespace(read=real)
    given: list[Coroutine[object, object, object]] = []

    async def read() -> object:
        return outside.read()

    def target() -> Coroutine[object, object, object]:
        given.append(read())
        return given[-1]

    async def test() -> None:
        with pytest.raises(RuntimeError, match="test that is not async"):
            next(run(target, [Patch(outside.read)]))

    asyncio.run(test())

    # Closed, rather than left to be warned about as never awaited.
    assert [inspect.getcoroutinestate(made) for made in given] == ["CORO_CLOSED"]


class RefusesAll(type):
    def __setattr__(cls, name: str, value: object) -> None:
        raise AttributeError(f"{name} is fixed")


class Fixed(metaclass=RefusesAll):
    def read(self) -> str:
        return "real"


def test_a_class_that_refuses_the_stand_in_is_not_told_to_name_itself():
    with pytest.raises(AttributeError, match="read is fixed") as refused:
        next(run(lambda: Fixed().read(), [Patch(Fixed.read)]))

    assert not hasattr(refused.value, "__notes__")
