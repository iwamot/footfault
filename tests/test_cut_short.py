"""Streams that end before their last item, as a dropped connection can look."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from types import SimpleNamespace

import pytest

from footfault import Boundary, cases, raises

EACH_END = [["a", "b"], [], ["a"], ["a", "b"]]


@pytest.mark.parametrize("answered", [False, True])
def test_a_stream_ends_where_it_is_cut_short(answered: bool):
    closed: list[str] = []

    async def lines() -> AsyncIterator[str]:
        try:
            yield "a"
            yield "b"
        finally:
            closed.append("lines")

    api = SimpleNamespace(lines=lines)

    async def target() -> list[str]:
        got = [line async for line in api.lines()]
        assert closed == ["lines"]
        return got

    ends = raises(StopAsyncIteration, answered=answered)
    runs = cases(target, [Boundary(api, "lines", failures=[ends])], before=closed.clear)

    assert [case.result for case in runs] == EACH_END


def test_a_generator_ends_where_it_is_cut_short_with_the_value_it_is_given():
    def lines() -> Generator[str, None, str]:
        yield "a"
        yield "b"
        return "whole"

    api = SimpleNamespace(lines=lines)

    def target() -> tuple[list[str], str]:
        got: list[str] = []

        def taking() -> Generator[str, None, str]:
            return (yield from api.lines())

        taken = taking()
        while True:
            try:
                got.append(next(taken))
            except StopIteration as end:
                return got, end.value

    ends = raises(lambda: StopIteration("cut"))
    runs = cases(target, [Boundary(api, "lines", failures=[ends])])

    assert [case.result for case in runs] == [
        (got, "cut" if at else "whole") for at, got in enumerate(EACH_END)
    ]


def test_a_stream_that_lasts_in_being_cut_short_gives_nothing_more():
    async def lines() -> AsyncIterator[str]:
        yield "a"
        yield "b"

    api = SimpleNamespace(lines=lines)

    async def target() -> list[list[str]]:
        return [[line async for line in api.lines()] for _ in range(2)]

    ends = raises(StopAsyncIteration, lasting=True)
    runs = cases(target, [Boundary(api, "lines", failures=[ends])])
    whole = ["a", "b"]

    assert [case.result for case in runs] == [
        [whole, whole],
        *([got, []] for got in EACH_END[1:]),
        *([whole, got] for got in EACH_END[1:]),
    ]


def test_a_failure_is_shown_as_its_label():
    assert str(raises(StopAsyncIteration)) == "StopAsyncIteration()"
