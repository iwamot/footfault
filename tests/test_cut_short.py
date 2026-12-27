"""Streams that end before their last item, as a dropped connection can look."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from types import SimpleNamespace

from footfault import Failure, Patch, run

EACH_END = [["a", "b"], [], ["a"], ["a", "b"]]


def test_a_stream_ends_where_it_is_cut_short():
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

    ends = Failure(StopAsyncIteration)
    runs = run(target, [Patch(api.lines, failures=[ends])], reset=[closed.clear])

    assert [result.return_value for result in runs] == EACH_END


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

    ends = Failure(StopIteration("cut"))
    runs = run(target, [Patch(api.lines, failures=[ends])])

    assert [result.return_value for result in runs] == [
        (got, "cut" if at else "whole") for at, got in enumerate(EACH_END)
    ]


def test_a_failure_is_shown_as_its_label():
    assert str(Failure(StopAsyncIteration)) == "StopAsyncIteration()"
