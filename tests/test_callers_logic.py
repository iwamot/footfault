"""Who makes a call and how a call gives its result, from what was seen by hand."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Callable, Iterator
from functools import partial
from itertools import product

import pytest

from footfault import Patch
from footfault._callers_logic import (
    _TOOLS,
    _called_by_a_patch,
    _Caller,
    _got_there_by_a_tool,
    _how_it_gives,
    _reads_as,
)

SEND = Patch(print)
SAVE = Patch(open)

CODE = _Caller("app", is_code=True)
LIBRARY = _Caller("json.decoder")
NAMELESS = _Caller()
OUTSIDER = _Caller("tests.fakes", is_code=True, is_outsider=True)
HELPER = _Caller("footfault._runs", is_footfaults=True)
RUN = _Caller("footfault._runs", is_footfaults=True, is_run=True)
SENDING = _Caller("footfault._runs", is_footfaults=True, patch=SEND)
SAVING = _Caller("footfault._runs", is_footfaults=True, patch=SAVE)
TOOL = _Caller("coverage.collector")
EVERY = [CODE, LIBRARY, NAMELESS, OUTSIDER, HELPER, RUN, SENDING, SAVING, TOOL]
STACKS = [list(stack) for size in range(4) for stack in product(EVERY, repeat=size)]


def test_a_patch_that_calls_through_no_code_makes_the_call_whatever_called_it():
    for rest in STACKS:
        for between in ([], [LIBRARY], [OUTSIDER], [OUTSIDER, LIBRARY, HELPER]):
            assert _called_by_a_patch([*between, SENDING, *rest]) is SEND


def test_what_the_code_calls_is_made_by_no_patch_even_where_a_patch_called_it_back():
    for rest in STACKS:
        for ahead in ([], [LIBRARY], [OUTSIDER], [OUTSIDER, NAMELESS]):
            assert _called_by_a_patch([*ahead, CODE, *rest]) is None


def test_no_patch_from_ahead_of_the_run_makes_a_call():
    for rest in STACKS:
        for ahead in ([], [LIBRARY], [OUTSIDER], [HELPER]):
            assert _called_by_a_patch([*ahead, RUN, *rest]) is None


def test_a_given_function_is_passed_over_only_as_the_one_that_makes_the_call():
    for rest in STACKS:
        made = _called_by_a_patch([OUTSIDER, *rest])
        assert made is _called_by_a_patch([LIBRARY, *rest])
        # Further off, it is code that the call was called back by.
        assert _called_by_a_patch([LIBRARY, OUTSIDER, *rest]) is None


def test_what_is_neither_code_nor_a_stand_in_makes_no_difference_to_who_calls():
    for stack in STACKS:
        for at in range(1, len(stack) + 1):
            for passed in (LIBRARY, NAMELESS, HELPER, TOOL):
                longer = [*stack[:at], passed, *stack[at:]]
                assert _called_by_a_patch(longer) is _called_by_a_patch(stack)


@pytest.mark.parametrize("tool", _TOOLS)
def test_a_tool_is_known_by_its_package_whatever_called_it(tool: str):
    for rest in STACKS:
        for ahead in ([], [LIBRARY], [NAMELESS, LIBRARY]):
            for module in (tool, f"{tool}.inner"):
                assert _got_there_by_a_tool([*ahead, _Caller(module), *rest])
            for module in (f"{tool}s", f"my.{tool}", tool.upper(), "", 1):
                other = [*ahead, _Caller(module), *rest]
                assert _got_there_by_a_tool(other) is _got_there_by_a_tool(rest)


def test_what_the_code_or_footfault_got_to_is_of_no_tool_whatever_called_them():
    for rest in STACKS:
        for nearest in (CODE, OUTSIDER, HELPER, RUN, SENDING):
            assert not _got_there_by_a_tool([nearest, *rest])
            assert not _got_there_by_a_tool([LIBRARY, nearest, *rest])
        # Code kept in a file of the same name as a tool is still the code.
        assert not _got_there_by_a_tool([_Caller("pdb", is_code=True), *rest])


def at_once(_: object = None) -> int:
    return 1


async def awaited(_: object = None) -> int:
    return 1


async def stream(_: object = None) -> AsyncIterator[int]:
    yield 1


def items(_: object = None) -> Iterator[int]:
    yield 1


GIVEN: dict[str, Callable[[object], bool]] = {
    "stream": inspect.isasyncgen,
    "awaited": inspect.iscoroutine,
    "items": inspect.isgenerator,
}


@pytest.mark.parametrize("function", [at_once, awaited, stream, items])
def test_how_a_call_gives_is_what_calling_it_shows(function: Callable[..., object]):
    kind = type("Kind", (), {"__call__": function, "method": function})
    itself: list[Callable[..., object]] = [function, kind().method]
    by_class: list[Callable[..., object]] = [kind()]
    for calls, only_the_class in ((itself, False), (by_class, True)):
        for call in calls:
            for wrapped in (call, partial(call), partial(partial(call))):
                gives, by_its_class = _how_it_gives(wrapped)

                given = wrapped()
                shown = [name for name, is_kind in GIVEN.items() if is_kind(given)]
                assert [gives] == (shown or ["at once"])
                assert by_its_class is (only_the_class and gives != "at once")
                if inspect.iscoroutine(given):
                    given.close()


@pytest.mark.parametrize("error", [AttributeError, KeyError])
def test_a_call_that_fails_to_say_what_it_is_gives_as_its_class_says(
    error: type[Exception],
):
    def refuse(_: object, name: str) -> object:
        raise error(name)

    for function, gives in ((at_once, "at once"), (awaited, "awaited")):
        kind = type("Kind", (), {"__call__": function, "__getattr__": refuse})
        assert _how_it_gives(kind()) == (gives, gives != "at once")


class Kept:
    def method(self) -> None: ...

    @classmethod
    def of_class(cls) -> None: ...


# Calls that are bound, each with what its class holds.
BOUND: list[tuple[Callable[..., object], object]] = [
    (Kept().method, vars(Kept)["method"]),
    (Kept.of_class, vars(Kept)["of_class"].__func__),
    ([].append, vars(list)["append"]),
    (dict.fromkeys, vars(dict)["fromkeys"]),
    ((1).__add__, vars(int)["__add__"]),
]


def test_a_call_whose_owner_is_not_recorded_is_signed_as_what_its_class_holds():
    for call, held in BOUND:
        named_as, signed_as = _reads_as(call, 1)
        assert signed_as is held
        assert getattr(named_as, "__name__", None) == getattr(held, "__name__", None)
        # Recorded with what it is bound to, or bound to nothing, it is itself.
        assert _reads_as(call, 0) == (call, call)
    for call in (at_once, Kept, partial(at_once)):
        for unrecorded in (0, 1):
            assert _reads_as(call, unrecorded) == (call, call)
