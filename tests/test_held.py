"""What is told of the calls that objects hold."""

from __future__ import annotations

import collections
import datetime as dt
import json
import pathlib
import re
from collections.abc import Callable
from types import ModuleType

import pytest

from footfault._held import _given, _package, is_fixed, is_same_call


class Plain:
    def one(self) -> None: ...

    def other(self) -> None: ...

    @classmethod
    def of_class(cls) -> None: ...

    @staticmethod
    def static() -> None: ...


class Slotted:
    __slots__ = ()


class Number(int): ...


class Keeping:
    """Gives as attributes what it keeps under names, in a dict or in a slot, and
    lets out what the dict raises for a name it does not have."""

    __slots__ = ("filled", "kept", "unfilled")

    def __init__(self, kept: dict[str, object]) -> None:
        self.kept = kept
        self.filled = kept

    def __getattr__(self, name: str) -> object:
        return self.kept[name]


KINDS = [
    *(Plain, Slotted, Number, pathlib.Path, json.JSONDecoder, collections.Counter),
    *(object, type, int, str, dict, type(None), type(len), type(json)),
    *(dt.datetime, re.Pattern, collections.OrderedDict, collections.deque),
]


@pytest.mark.parametrize("kind", KINDS)
def test_a_type_is_fixed_where_python_refuses_to_change_it(kind: type):
    try:
        type.__setattr__(kind, "_footfault_was_here", 1)
    except TypeError:
        refused = True
    else:
        type.__delattr__(kind, "_footfault_was_here")
        refused = False

    assert is_fixed(kind) is refused


@pytest.mark.parametrize(
    "owner", [Plain(), Slotted(), Number(1), 1, "a", {}, None, len, json, object()]
)
def test_an_object_is_fixed_as_its_type_is(owner: object):
    assert is_fixed(owner) is is_fixed(type(owner))


ONE, OTHER = Plain(), Plain()
EMPTY, AS_EMPTY = [], []
# Each gets a call anew, and no two get the same.
CALLS: list[Callable[[], object]] = [
    lambda: ONE.one,
    lambda: ONE.other,
    lambda: OTHER.one,
    lambda: Plain.one,
    lambda: ONE.of_class,
    lambda: ONE.static,
    lambda: EMPTY.append,
    lambda: EMPTY.pop,
    lambda: AS_EMPTY.append,
    lambda: EMPTY.__len__,
    lambda: EMPTY.__repr__,
    lambda: AS_EMPTY.__len__,
    lambda: list.append,
    lambda: len,
    lambda: json.dumps,
    lambda: 1,
    lambda: None,
]


def test_a_call_is_the_same_only_as_itself_got_again():
    for nth, one in enumerate(CALLS):
        for mth, other in enumerate(CALLS):
            assert is_same_call(one(), other()) is (nth == mth)
    # The class gives what its instances do.
    assert is_same_call(ONE.of_class, Plain.of_class)
    assert is_same_call(ONE.static, Plain.static)


def test_what_an_object_has_under_a_name_is_given_and_nothing_where_it_has_none():
    held: list[object] = [0, "", [], len, ONE]
    for one in held:
        kept: dict[str, object] = {"one": one}
        plain, module = Plain(), ModuleType("module")
        vars(plain)["one"] = vars(module)["one"] = one
        kind = type("Kind", (), {"one": one})
        for owner in (plain, module, kind, Keeping(kept)):
            assert _given(owner, "one") is one
            assert _given(owner, "other_one") is None
        assert _given(Keeping(kept), "filled") is kept
        assert _given(Keeping(kept), "unfilled") is None
        assert kept == {"one": one}


@pytest.mark.parametrize("package", ["sqlite3", "json", "a_b", "x_"])
def test_every_module_of_a_package_is_of_that_package(package: str):
    for start in ("", "_"):
        for rest in ("", ".dbapi2", "._inner", ".a.b"):
            assert _package(f"{start}{package}{rest}") == package
