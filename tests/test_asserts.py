"""Where the `assert`s of an assertion are."""

from __future__ import annotations

import functools
import inspect
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from footfault import Failure, Patch, run
from footfault._asserts import Asserts, _asserted, _asserts, _codes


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


def asserting(given: int) -> int:
    assert given
    twice = 2 * given
    assert twice, "none"
    return twice


def test_the_instructions_of_the_asserts_are_told_unless_the_source_cannot_be_read():
    lines, first = inspect.getsourcelines(asserting)
    starts = [first + nth for nth, line in enumerate(lines) if "assert " in line]
    unreadable = [
        Failure(FileNotFoundError("gone")),
        Failure(PermissionError("not yours")),
        # What is there now is not what Python ran.
        Failure(b"def (", label="no Python"),
        Failure(b"\0", label="a null byte"),
    ]
    patches = [Patch(Path.read_bytes, failures=unreadable)]
    for result in run(_asserted, patches, args=[asserting.__code__]):
        if result.failures():
            assert result.raised is None
            assert result.return_value is None
        else:
            assert result.return_value is not None
            found = {line for line, _ in result.return_value.values()}
            assert sorted(found) == starts


class Report:
    def is_whole(self) -> bool:
        return True


def test_what_follows_an_assertion_is_given_back_however_the_assertion_ends():
    report = Report()
    asserts = Asserts()

    def whole() -> None:
        assert report.is_whole()

    def followed() -> None:
        with asserts.followed(whole):
            whole()

    def followers() -> list[str | None]:
        return [sys.monitoring.get_tool(each) for each in range(6)]

    before = followers()
    failures = [Failure(False, label="half"), Failure(KeyError("no report"))]
    patches = [Patch(report.is_whole, failures=failures)]
    for result in run(followed, patches, reset=[asserts]):
        assert followers() == before
        assert asserts.reached
        if not result.failures():
            assert result.raised is None
        elif failures[0] in result.failures():
            assert isinstance(result.raised, AssertionError)
        else:
            assert result.raised is failures[1].effect
