"""The parts of `_runs` that put a call in a place and back, each on its own with the
owner of the place failing."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from footfault import Failure, Patch, Result, run
from footfault._runs import (
    _MISSING,
    _Bound,
    _BoundData,
    _Known,
    _Place,
    _replaced,
)

NOT_THERE = [Failure(AttributeError("send")), Failure(KeyError("send"))]
REFUSED = Failure(AttributeError("read-only"))
LOST = Failure(OSError("lost"))


def real() -> str:
    return "real"


def other() -> str:
    return "other"


class Client:
    """Has a say in what is set on it."""

    def send(self) -> str:
        return "sent"

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)


class Kept:
    """Gives its call by a property, which keeps it elsewhere."""

    def __init__(self) -> None:
        self.kept: dict[str, Callable[[], str]] = {"send": real}

    def read(self) -> Callable[[], str]:
        return self.kept["send"]

    def keep(self, send: Callable[[], str]) -> None:
        self.kept["send"] = send

    def drop(self) -> None:
        del self.kept["send"]

    @property
    def send(self) -> Callable[[], str]:
        return self.read()

    @send.setter
    def send(self, send: Callable[[], str]) -> None:
        self.keep(send)

    @send.deleter
    def send(self) -> None:
        self.drop()


class Report:
    def write(self) -> str:
        return "written"


class MakesUp:
    """Gives its call as it is asked for it."""

    def __getattr__(self, name: str) -> object:
        if name != "send":
            raise AttributeError(name)
        return real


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


def test_what_an_owner_cannot_give_yet_is_not_held():
    place = _Place(Kept(), "send")
    patches = [Patch(Kept.read, failures=[REFUSED, LOST])]
    for result in run(_Place._look, patches, args=[place]):
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value is (_MISSING if result.failures() else real)


def test_the_call_of_an_owner_is_what_it_gives_or_raises():
    place = _Place(MakesUp(), "send")
    patches = [Patch(MakesUp.__getattr__, failures=[*NOT_THERE, LOST])]
    for result in run(_Place.call, patches, args=[place]):
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
        else:
            assert result.return_value is real


def test_an_owner_that_cannot_give_a_call_gives_none():
    place = _Place(MakesUp(), "send")
    patches = [Patch(MakesUp.__getattr__, failures=NOT_THERE)]
    for result in run(_Place._gives, patches, args=[place]):
        assert result.raised is None
        assert result.return_value is (_MISSING if result.failures() else real)


def test_an_owner_that_refuses_a_call_can_be_put_back_as_it_was():
    client = Client()
    place = _Place(client, "send")

    def sets_and_raises(owner: Client, name: str, value: object) -> None:
        object.__setattr__(owner, name, value)
        raise LookupError(name)

    late = Failure(sets_and_raises, label="sets, then raises")
    patches = [Patch(Client.__setattr__, failures=[REFUSED, late])]
    for result in run(_Place.fill, patches, args=[place, other], reset=[place]):
        assert vars(client) == ({} if REFUSED in result.failures() else {"send": other})
        if result.failures():
            told = "\n".join(getattr(result.raised, "__notes__", []))
            assert isinstance(result.raised, AttributeError | LookupError)
            # What the owner has after all needs no other place.
            assert ("Give `Client.send` instead" in told) == (
                REFUSED in result.failures()
            )
        place.put_back()
        assert vars(client) == {}


def test_a_call_is_put_unasked_only_where_that_puts_it_there():
    owner = Kept()
    place = _Place(owner, "send")
    refused = [REFUSED, Failure(TypeError("no one can change it"))]
    patches = [Patch(Kept.keep, failures=refused)]
    for result in run(
        _Place._takes_it_unasked, patches, args=[place, other], reset=[place]
    ):
        assert result.raised is None
        assert result.return_value is (not result.failures())
        assert owner.send is (real if result.failures() else other)


def test_a_call_that_could_not_be_put_back_can_be_later():
    client = Client()
    client.send = real
    place = _Place(client, "send")
    place.fill(other)
    patches = [Patch(Client.__setattr__, failures=[REFUSED, LOST])]
    for result in run(_Place.put_back, patches, args=[place], reset=[place]):
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
            assert vars(client) == {"send": other}
            place.put_back()
        assert vars(client) == {"send": real}


def test_a_call_only_the_owner_finds_is_put_back_though_it_cannot_be_deleted():
    wrapped = Client()
    wrapped.send = real
    place = _Place(Proxy(wrapped), "send")
    assert place.call() is real
    place.fill(other)
    patches = [
        Patch(Proxy.__delattr__, failures=[REFUSED]),
        Patch(Proxy.__setattr__, failures=[LOST]),
    ]
    for result in run(_Place._put_back_beyond, patches, args=[place], reset=[place]):
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.raised is None
            assert vars(wrapped) == {"send": real}


def test_every_call_is_put_back_however_the_run_or_an_owner_fails():
    first, second = Client(), Client()
    report = Report()

    def within() -> list[str]:
        with _replaced([Patch(first.send), Patch(second.send)], Result(), []):
            assert "send" in vars(first)
            assert "send" in vars(second)
            return [first.send(), second.send(), report.write()]

    patches = [
        Patch(Client.__setattr__, failures=[REFUSED]),
        Patch(report.write, failures=[LOST]),
    ]
    for result in run(within, patches):
        assert vars(first) == vars(second) == {}
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
        else:
            assert result.return_value == ["sent", "sent", "written"]


def bound(kind: type[_Bound]) -> _Bound:
    """What stands in the class for the property that gives the call."""
    held = vars(Kept)["send"]
    known = _Known(Patch(held), Kept, "send", is_home=True)
    return kind(known, held, False, Result(), set())


def test_what_a_property_raises_is_what_the_code_gets():
    owner = Kept()
    patches = [Patch(Kept.read, failures=[REFUSED, LOST])]
    for result in run(_Bound.__get__, patches, args=[bound(_Bound), owner, Kept]):
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
        else:
            call = result.return_value
            assert callable(call)
            assert call is not real
            assert call() == "real"


@pytest.mark.parametrize(
    ("change", "given", "by", "after"),
    [
        (_BoundData.__set__, [other], Kept.keep, {"send": other}),
        (_BoundData.__delete__, [], Kept.drop, {}),
    ],
)
def test_what_is_set_or_deleted_goes_where_the_property_puts_it(
    change: Callable[..., None],
    given: list[object],
    by: Callable[..., None],
    after: dict[str, object],
):
    owner = Kept()
    patches = [Patch(by, failures=[REFUSED, LOST])]
    for result in run(
        change, patches, args=[bound(_BoundData), owner, *given], reset=[owner]
    ):
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
            assert owner.kept == {"send": real}
        else:
            assert owner.kept == after
