"""Where the `assert`s of an assertion are."""

from __future__ import annotations

import functools
from collections.abc import Callable

import pytest

from footfault._asserts import _asserts, _codes


def outer() -> object:
    def middle() -> object:
        def inner() -> None: ...

        return inner

    return middle, lambda: None


class Holding:
    def method(self) -> None: ...

    def __call__(self) -> None:
        def within() -> None: ...

        within()


WITH_CODE: list[tuple[Callable[..., object], list[str]]] = [
    (outer, ["<lambda>", "inner", "middle", "outer"]),
    (lambda: None, ["<lambda>"]),
    (Holding().method, ["method"]),
    (Holding(), ["__call__", "within"]),
    (len, []),
    ([].append, []),
    (int, []),
]


@pytest.mark.parametrize(("assertion", "names"), WITH_CODE)
def test_the_code_of_an_assertion_is_all_that_is_written_in_it(
    assertion: Callable[..., object], names: list[str]
):
    once = functools.partial(assertion, 1)
    for given in (assertion, once, functools.partial(once, key=2)):
        found = [code.co_name for code in _codes(given)]
        # What Python makes of the annotations is code of its own.
        assert sorted(name for name in found if name != "__annotate__") == names


# Each piece of code, with the `assert`s in it.
PIECES = {
    "x = 1": [],
    "text = 'assert x'  # assert y": [],
    "assert x": ["assert x"],
    "é = 'é'; assert é, 'é'": ["assert é, 'é'"],
    "assert (\n    x\n    == y\n)": ["assert (\n    x\n    == y\n)"],
    "if x:\n    assert y; assert z": ["assert y", "assert z"],
    "def f():\n    for x in y:\n        assert x": ["assert x"],
}


@pytest.mark.parametrize("last", PIECES)
@pytest.mark.parametrize("first", PIECES)
def test_an_assert_is_found_from_its_start_to_its_end(first: str, last: str):
    source = f"{first}\n{last}\n".encode()
    lines = source.splitlines(keepends=True)

    def at(place: tuple[int, int]) -> int:
        line, column = place
        return sum(map(len, lines[: line - 1])) + column

    found = [source[at(start) : at(end)].decode() for start, end in _asserts(source)]

    assert sorted(found) == sorted(PIECES[first] + PIECES[last])
