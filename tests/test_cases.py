"""The runs `cases` makes, and what each boundary leaves behind."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import itertools
import linecache
import re
import threading
import time
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import ModuleType
from typing import assert_type, cast

import pytest

from footfault import (
    Boundary,
    Case,
    Failure,
    NoBoundaryCalled,
    RunsDiffer,
    cases,
    raises,
    returns,
)


class Refused(Exception):
    pass


class Lost(Exception):
    pass


def met(case: Case) -> list[str | None]:
    """The label of the failure each call of a run met, None where none."""
    return [None if c.failure is None else c.failure.label for c in case.calls]


def failed_at(case: Case) -> list[int]:
    """The positions of the calls a run failed."""
    return [at for at, call in enumerate(case.calls) if call.failure is not None]


def module(**functions: object) -> ModuleType:
    """A module standing for the outside world, holding `functions`."""
    outside = ModuleType("outside")
    outside.__dict__.update(functions)
    return outside


def test_each_call_fails_alone_in_every_way_and_then_with_those_like_it():
    outside = module(read=lambda key: "real", write=lambda key: None)
    read = Boundary(
        outside,
        "read",
        answer=lambda key: key.upper(),
        failures=[raises(Refused), returns("empty", lambda: "")],
    )
    write = Boundary(
        outside,
        "write",
        answer=lambda key: True,
        failures=[returns("not written", lambda: False)],
    )

    def target() -> list[object]:
        got: list[object] = []
        for key in ("a", "b"):
            try:
                got.append(outside.read(key))
            except Refused:
                got.append("refused")
        got.append(outside.write("c"))
        return got

    runs = list(cases(target, [read, write]))

    assert [(str(r), r.result) for r in runs] == [
        ("no call failing", ["A", "B", True]),
        ("call #0 to outside.read('a') failing with Refused()", ["refused", "B", True]),
        ("call #0 to outside.read('a') failing with empty", ["", "B", True]),
        ("call #1 to outside.read('b') failing with Refused()", ["A", "refused", True]),
        ("call #1 to outside.read('b') failing with empty", ["A", "", True]),
        ("call #2 to outside.write('c') failing with not written", ["A", "B", False]),
        (
            (
                "call #0 to outside.read('a') and every one after it failing with"
                " Refused()"
            ),
            ["refused", "refused", True],
        ),
    ]
    assert [(c.args, c.kwargs) for c in runs[0].calls] == [
        (("a",), {}),
        (("b",), {}),
        (("c",), {}),
    ]
    # Each call meets the failure its run fails it with, and no other.
    assert [met(r) for r in runs] == [
        [None, None, None],
        ["Refused()", None, None],
        ["empty", None, None],
        [None, "Refused()", None],
        [None, "empty", None],
        [None, None, "not written"],
        ["Refused()", "Refused()", None],
    ]
    # The call failed is the one the run with none failing made there.
    assert [
        r.failed_call and replace(r.failed_call, failure=None) for r in runs[1:]
    ] == [runs[0].calls[r.failed_at or 0] for r in runs[1:]]
    assert runs[0].failed_call is None
    # Every run leaves the real functions in place.
    assert outside.read("x") == "real"


def test_before_runs_ahead_of_every_run():
    outside = module(read=lambda: "real")
    seen: list[str] = []
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    def target() -> None:
        seen.append("target")
        try:
            outside.read()
        except Refused:
            pass

    list(cases(target, [read], before=lambda: seen.append("before")))

    assert seen == ["before", "target", "before", "target"]


def test_before_calls_the_real_boundaries():
    outside = module(read=lambda: "real")
    seen: list[object] = []
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    def target() -> None:
        try:
            seen.append(outside.read())
        except Refused:
            seen.append("refused")

    runs = list(cases(target, [read], before=lambda: seen.append(outside.read())))

    assert seen == ["real", "ok", "real", "refused"]
    assert [len(case.calls) for case in runs] == [1, 1]


def test_async_boundaries_and_targets_run_on_an_event_loop():
    async def real(key: str) -> str:
        return "real"

    async def answer(key: str) -> str:
        await asyncio.sleep(0)
        return key.upper()

    outside = module(read=real)
    read = Boundary(
        outside,
        "read",
        answer=answer,
        failures=[raises(Refused), returns("empty", lambda: "")],
    )

    async def target() -> list[str]:
        got = []
        for key in ("a", "b"):
            try:
                got.append(await outside.read(key))
            except Refused:
                got.append("refused")
        return got

    runs = list(cases(target, [read]))

    assert [r.result for r in runs] == [
        ["A", "B"],
        ["refused", "B"],
        ["", "B"],
        ["A", "refused"],
        ["A", ""],
        ["refused", "refused"],
    ]
    assert outside.read is real


class Client:
    """A client the code under test calls methods of."""

    def read(self) -> str:
        return "real"

    async def fetch(self) -> str:
        return "real"

    @staticmethod
    def connect() -> str:
        return "real"

    @classmethod
    def default(cls) -> str:
        return "real"


def test_a_method_on_an_instance_is_put_back_by_removing_the_stand_in():
    client = Client()
    read = Boundary(client, "read", answer=lambda: "ok", failures=[raises(Refused)])
    fetch = Boundary(client, "fetch", answer=lambda: "ok", failures=[])

    async def target() -> str:
        try:
            return client.read() + await client.fetch()
        except Refused:
            return "refused"

    assert [r.result for r in cases(target, [read, fetch])] == ["okok", "refused"]
    assert vars(client) == {}
    assert client.read() == "real"


def test_a_method_on_a_class_is_put_back_as_it_was():
    original = Client.read
    read = Boundary(Client, "read", answer=lambda self: "ok", failures=[])

    assert [r.result for r in cases(lambda: Client().read(), [read])] == ["ok"]
    assert Client.read is original
    assert str(read) == "Client.read"


def test_each_step_of_a_stream_is_a_call_and_fails_on_its_own():
    async def real() -> AsyncIterator[str]:
        yield "real"

    async def answer() -> AsyncIterator[str]:
        for item in ("a", "b"):
            yield item

    outside = module(events=real)
    events = Boundary(
        outside,
        "events",
        answer=answer,
        failures=[raises(Refused), returns("garbled", lambda: "?")],
    )

    async def target() -> list[str]:
        got = []
        try:
            async for item in outside.events():
                got.append(item)
        except Refused:
            got.append("refused")
        return got

    runs = list(cases(target, [events]))

    assert [(str(r), r.result) for r in runs] == [
        ("no call failing", ["a", "b"]),
        ("call #0 to outside.events() step 0 failing with Refused()", ["refused"]),
        ("call #0 to outside.events() step 0 failing with garbled", ["?", "b"]),
        ("call #1 to outside.events() step 1 failing with Refused()", ["a", "refused"]),
        ("call #1 to outside.events() step 1 failing with garbled", ["a", "?"]),
        # The step that finds the stream has ended can fail too.
        (
            "call #2 to outside.events() step 2 failing with Refused()",
            ["a", "b", "refused"],
        ),
        ("call #2 to outside.events() step 2 failing with garbled", ["a", "b", "?"]),
    ]
    assert outside.events is real


def test_a_stream_answered_with_something_not_async_iterable_says_so():
    async def real() -> AsyncIterator[str]:
        yield "real"

    outside = module(events=real)
    events = Boundary(outside, "events", answer=lambda: ["a"], failures=[])

    async def target() -> list[str]:
        return [item async for item in outside.events()]

    with pytest.raises(TypeError, match="not async iterable"):
        list(cases(target, [events]))


def test_an_escaping_exception_names_the_failing_call():
    outside = module(read=lambda: "real")
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    with pytest.raises(Refused) as caught:
        list(cases(lambda: outside.read(), [read]))

    said, made, after = caught.value.__notes__
    assert said == "footfault: call #0 to outside.read() failing with Refused()"
    assert re.fullmatch(
        r"footfault: call #0 was made at \S*test_cases.py:\d+ in <lambda>", made
    )
    assert after == "footfault: after that: no more calls"
    assert outside.read() == "real"


class Slotted:
    """A client that holds its call in a slot."""

    __slots__ = ("read",)

    def __init__(self) -> None:
        self.read = lambda: "real"


def test_a_call_an_instance_holds_in_a_slot_is_put_back():
    client = Slotted()
    held = client.read
    boundary = Boundary(client, "read", failures=[raises(Refused)])

    def target() -> str:
        try:
            return client.read()
        except Refused:
            return "refused"

    assert [r.result for r in cases(target, [boundary])] == ["real", "refused"]
    assert client.read is held


class Branch(Client):
    """A client that inherits its static and class methods."""


def test_a_static_or_class_method_is_called_and_put_back_as_one():
    held = (vars(Client)["connect"], vars(Client)["default"])
    connect = Boundary(Client, "connect", failures=[raises(Refused)])
    default = Boundary(Client, "default", failures=[raises(Refused)])
    named = Boundary(
        Branch, "default", answer=lambda cls: cls.__name__, failures=[raises(Refused)]
    )

    def target() -> list[str]:
        calls = [
            Client.connect,
            Client().connect,
            Client.default,
            Client().default,
            Branch.default,
        ]
        given = []
        for call in calls:
            try:
                given.append(call())
            except Refused:
                given.append("refused")
        return given

    runs = list(cases(target, [connect, default, named]))

    assert runs[0].result == ["real", "real", "real", "real", "Branch"]
    assert [r.result for r in runs[1:]] == [
        ["refused", "real", "real", "real", "Branch"],
        ["real", "refused", "real", "real", "Branch"],
        ["real", "real", "refused", "real", "Branch"],
        ["real", "real", "real", "refused", "Branch"],
        ["real", "real", "real", "real", "refused"],
        ["refused", "refused", "real", "real", "Branch"],
        ["real", "real", "refused", "refused", "Branch"],
    ]
    # A class method is given the class it is called on.
    assert [c.args for c in runs[0].calls] == [(), (), (Client,), (Client,), (Branch,)]
    assert "default" not in vars(Branch)
    assert (vars(Client)["connect"], vars(Client)["default"]) == held
    assert Client().connect() == "real"
    assert Client.default() == "real"


ADVICE = (
    " Each run must make the same calls in the same order up to the call it"
    " fails: forget in `before` what an earlier run left behind, and run work"
    " handed to threads one at a time."
)


def test_a_run_that_makes_another_call_where_it_was_to_fail_one_stops_the_runs():
    # The first run looks a name up and keeps it; later runs only read.
    names: dict[str, str] = {}
    outside = module(look_up=lambda: "real", read=lambda: "real")
    look_up = Boundary(
        outside, "look_up", answer=lambda: "Ann", failures=[raises(Refused)]
    )
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    def target() -> str:
        if "me" not in names:
            names["me"] = outside.look_up()
        return outside.read()

    runs = cases(target, [look_up, read])
    next(runs)

    with pytest.raises(RunsDiffer) as caught:
        next(runs)

    assert str(caught.value) == (
        "Call #0 was to outside.look_up in the run with no call failing,"
        " but to outside.read in the run meant to fail it with Refused()." + ADVICE
    )
    assert outside.read() == "real"


LOOK_UP = (
    "Name each boundary's owner as the code under test looks the call up: a"
    " function imported with `from module import name` is looked up on the"
    " importing module."
)


def test_a_run_that_calls_another_boundary_of_the_same_name_says_it_is_another():
    # Two objects alike, each the owner of one boundary; the target picks
    # one by how many runs have gone.
    first, second = module(read=lambda: "real"), module(read=lambda: "real")
    boundaries = [
        Boundary(first, "read", failures=[raises(Refused)]),
        Boundary(second, "read"),
    ]
    picked = itertools.cycle([first, second])

    def target() -> str:
        return next(picked).read()

    runs = cases(target, boundaries)
    next(runs)

    with pytest.raises(RunsDiffer) as caught:
        next(runs)

    assert str(caught.value) == (
        "Call #0 was to outside.read in the run with no call failing, but to"
        " another boundary named outside.read in the run meant to fail it with"
        " Refused()." + ADVICE
    )


class Answering:
    def __call__(self) -> str:
        return "real"


@pytest.mark.parametrize(
    ("of_class", "name", "advice"),
    [
        (
            False,
            "__call__",
            (
                "Python looks `__call__` up on the class of an object it calls"
                " it for, so name `Answering` as the owner."
            ),
        ),
        (True, "__call__", LOOK_UP),
        (False, "__hidden", LOOK_UP),
        (False, "unused", LOOK_UP),
    ],
)
def test_only_a_special_method_named_on_an_instance_is_told_to_name_its_class(
    of_class: bool, name: str, advice: str
):
    called = Answering()
    owner = Answering if of_class else called
    boundary = Boundary(owner, name, failures=[raises(Refused)])
    vars(called).update({"__hidden": called, "unused": called})

    # Got before the runs, so none of them reaches a stand-in.
    taken = Answering.__call__

    with pytest.raises(NoBoundaryCalled) as caught:
        next(cases(lambda: taken(called), [boundary]))

    assert str(caught.value) == (
        f"The run with no call failing called none of Answering.{name}. {advice}"
    )


class Hiding:
    def __read(self) -> str:
        return "real"

    def read(self) -> str:
        return self.__read()


@pytest.mark.parametrize(
    ("name", "note"),
    [
        ("absent", "footfault: looking up Hiding.absent"),
        ("__absent__", "footfault: looking up Hiding.__absent__"),
        (
            "__read",
            (
                "footfault: looking up Hiding.__read. A name that starts with"
                " two underscores is kept as `_Hiding__read`, so name that."
            ),
        ),
    ],
)
def test_a_name_the_owner_lacks_names_the_boundary(name: str, note: str):
    with pytest.raises(AttributeError) as caught:
        next(cases(lambda: Hiding().read(), [Boundary(Hiding, name)]))

    assert caught.value.__notes__ == [note]


def test_cases_that_are_never_taken_warn_where_they_were_made():
    outside = module(read=lambda: "real")
    boundaries = [Boundary(outside, "read", failures=[raises(OSError)])]

    with pytest.warns(RuntimeWarning, match="never taken, so nothing ran") as caught:
        cases(outside.read, boundaries)

    (warning,) = caught
    assert warning.filename == __file__
    assert linecache.getline(__file__, warning.lineno).strip() == (
        "cases(outside.read, boundaries)"
    )


@pytest.mark.filterwarnings("error")
def test_cases_that_are_left_after_the_first_do_not_warn():
    outside = module(read=lambda: "real")
    runs = cases(lambda: outside.read(), [Boundary(outside, "read")])

    with warnings.catch_warnings(record=True) as caught:
        assert next(runs).result == "real"
        del runs

    assert caught == []


def test_a_target_that_gives_a_generator_is_told_to_take_its_items():
    outside = module(read=lambda: "real")
    boundary = Boundary(outside, "read", failures=[raises(OSError)])

    def lines() -> Iterator[str]:
        yield outside.read()

    async def lines_async() -> AsyncIterator[str]:
        yield outside.read()

    said = [
        "The run with no call failing called none of outside.read. The target"
        " gave a generator, which runs nothing until its items are taken: take"
        f" them in the target, as `{taking}` does."
        for taking in ("list(...)", "[... async for ...]")
    ]
    for target, expected in zip((lines, lines_async), said, strict=True):
        with pytest.raises(NoBoundaryCalled) as caught:
            next(cases(target, [boundary]))
        assert str(caught.value) == expected


def test_an_owner_given_as_text_is_told_to_be_the_object():
    with pytest.raises(AttributeError) as caught:
        next(cases(lambda: None, [Boundary("subprocess", "run")]))

    assert caught.value.__notes__ == [
        (
            "footfault: looking up str.run. Its owner is given as text: give the"
            " object itself, such as the module `subprocess`."
        )
    ]


def test_no_boundary_at_all_leaves_nothing_to_fail():
    with pytest.raises(NoBoundaryCalled, match=r"^No boundary is given, so there is"):
        next(cases(lambda: None, []))


def test_what_before_raises_names_the_run_it_was_to_start():
    outside = module(read=lambda: "real")
    boundary = Boundary(outside, "read", failures=[raises(Refused)])

    def target() -> str:
        try:
            return outside.read()
        except Refused:
            return outside.read()

    named = [
        "no call failing",
        "call #0 to outside.read() failing with Refused()",
        (
            "call #0 to outside.read() failing with Refused(), then call #1 to"
            " outside.read() failing with Refused()"
        ),
    ]
    for failing, run in enumerate(named):
        made = [0]

        def before(made: list[int] = made, failing: int = failing) -> None:
            if made[0] == failing:
                raise OSError
            made[0] += 1

        with pytest.raises(OSError) as caught:
            list(cases(target, [boundary], before=before))

        assert caught.value.__notes__ == [
            f"footfault: in `before`, ahead of the run with {run}"
        ]


def test_boundaries_the_code_goes_past_stop_the_runs():
    # The code took `read` from the module before the runs, as
    # `from outside import read` does, so replacing it there misses it.
    outside = module(read=lambda: "real", write=lambda: None)
    write = Boundary(outside, "write")
    read = Boundary(outside, "read", failures=[raises(OSError)])
    taken = outside.read

    with pytest.raises(NoBoundaryCalled) as caught:
        next(cases(lambda: taken(), [read, write]))

    assert str(caught.value) == (
        "The run with no call failing called none of outside.read,"
        " outside.write. " + LOOK_UP
    )
    assert outside.read() == "real"


def test_a_target_that_is_the_call_itself_is_told_to_look_it_up_as_it_runs():
    outside = module(read=lambda: "real")
    read = Boundary(outside, "read", failures=[raises(OSError)])

    with pytest.raises(NoBoundaryCalled) as caught:
        next(cases(outside.read, [read]))

    assert str(caught.value) == (
        "The run with no call failing called none of outside.read. The target"
        " is outside.read itself, got before the run replaced it: have the"
        " target look it up as it runs, as `lambda: owner.read()` does."
    )


def test_an_answer_that_raises_gives_its_own_exception_in_place_of_the_failure():
    def read() -> str:
        raise ValueError("refused")

    outside = module(read=lambda: "real")
    lost = raises(TimeoutError, answered=True)
    boundary = Boundary(outside, "read", answer=read, failures=[lost])

    def target() -> str:
        try:
            return outside.read()
        except (ValueError, TimeoutError) as error:
            return type(error).__name__

    runs = list(cases(target, [boundary]))

    assert [r.result for r in runs] == ["ValueError", "ValueError"]
    assert runs[1].calls[0].failure is lost


def test_a_run_that_makes_another_call_where_it_was_to_fail_one_fails_neither():
    # The first run reads; every later run writes in its place.
    runs_made: list[int] = []
    failed: list[str] = []
    outside = module(read=lambda: "real", write=lambda: "real")

    def refuse() -> str:
        failed.append("read")
        raise Refused

    gone = Failure("gone", refuse)
    read = Boundary(outside, "read", failures=[gone])
    write = Boundary(outside, "write", failures=[])

    def target() -> str:
        try:
            if len(runs_made) == 1:
                return outside.read()
            return outside.write() + outside.write()
        except Refused:
            return "refused"

    runs = cases(target, [read, write], before=lambda: runs_made.append(1))

    with pytest.raises(RunsDiffer):
        list(runs)

    assert failed == []


def test_a_failing_step_of_a_stream_takes_its_item_from_the_answer_first():
    made: list[str] = []

    async def lines() -> AsyncIterator[str]:
        for line in ("one", "two"):
            made.append(line)
            yield line

    outside = module(lines=lines)
    boundary = Boundary(outside, "lines", failures=[raises(Refused)])

    async def target() -> list[str] | str:
        try:
            return [line async for line in outside.lines()]
        except Refused:
            return "refused"

    made_by_run = []
    for _ in cases(target, [boundary], before=made.clear):
        made_by_run.append(list(made))

    assert made_by_run == [
        ["one", "two"],
        ["one"],
        ["one", "two"],
        ["one", "two"],
    ]


def test_calls_that_have_nothing_to_do_with_each_other_fail_alone_and_then_all():
    # Two stores are searched one after the other; a failed one is skipped.
    outside = module(read=lambda store: store)
    failures = [raises(TimeoutError), raises(ConnectionError)]
    boundary = Boundary(outside, "read", failures=failures)

    def search() -> list[str] | str:
        found = []
        for store in ("a", "b"):
            try:
                found.append(outside.read(store))
            except OSError:
                pass
        return found or "all failed"

    runs = list(cases(search, [boundary]))

    # Searching "b" is not brought about by "a" failing: it is searched anyway.
    # No two fail in ways of their own.
    assert [(r.failed_at, r.failure, r.result) for r in runs] == [
        (None, None, ["a", "b"]),
        (0, failures[0], ["b"]),
        (0, failures[1], ["b"]),
        (1, failures[0], ["a"]),
        (1, failures[1], ["a"]),
        (0, failures[0], "all failed"),
        (0, failures[1], "all failed"),
    ]
    assert [len(r.failed_calls) for r in runs] == [0, 1, 1, 1, 1, 2, 2]


def test_a_call_holds_the_arguments_themselves_as_the_code_leaves_them():
    outside = module(write=lambda data: None)
    boundary = Boundary(outside, "write", failures=[])

    def target() -> None:
        data = {"status": "pending"}
        outside.write(data)
        data["status"] = "done"

    (run,) = cases(target, [boundary])

    assert run.calls[0].args == ({"status": "done"},)


def test_changing_a_case_leaves_the_runs_still_to_come_as_planned():
    outside = module(read=lambda: "real", note=lambda: "noted")
    read = Boundary(outside, "read", failures=[raises(Refused)])
    note = Boundary(outside, "note", failures=[raises(Refused)])

    def target() -> str:
        try:
            return outside.read()
        except Refused:
            try:
                return outside.note()
            except Refused:
                return "refused"

    planned = []
    for case in cases(target, [read, note]):
        planned.append(failed_at(case))
        case.calls.clear()
        case.failed_at = None

    assert planned == [[], [0], [0, 1]]


def test_a_run_started_while_another_is_going_on_is_refused():
    outside = module(read=lambda: "real")
    inner = Boundary(outside, "read", answer=lambda: "inner", failures=[])
    outer = Boundary(outside, "read", answer=lambda: "outer", failures=[])
    started: list[str] = []

    def nested() -> str:
        next(
            cases(
                lambda: outside.read(),
                [inner],
                before=lambda: started.append("inner"),
            )
        )
        return outside.read()

    with pytest.raises(RuntimeError, match="Another run of `cases`"):
        list(cases(nested, [outer]))

    assert started == []
    assert outside.read() == "real"
    assert [r.result for r in cases(lambda: outside.read(), [inner])] == ["inner"]


def test_a_failure_made_directly_fails_one_call_and_is_not_answered_first():
    answered: list[int] = []

    def read(n: int) -> int:
        answered.append(n)
        return n

    def refuse(_: int) -> int:
        raise Refused

    outside = module(read=read)
    refused = Failure("refused", refuse)
    boundary = Boundary(outside, "read", failures=[refused])

    def target() -> list[int | str]:
        given: list[int | str] = []
        for n in (1, 2):
            try:
                given.append(outside.read(n))
            except Refused:
                given.append("refused")
        return given

    answered_by_run = []
    results = []
    for case in cases(target, [boundary], before=answered.clear):
        answered_by_run.append(list(answered))
        results.append(case.result)

    assert results == [[1, 2], ["refused", 2], [1, "refused"], ["refused"] * 2]
    assert answered_by_run == [[1, 2], [2], [1], []]


def test_a_long_run_tells_the_note_a_failure_brought_about_from_its_other_calls():
    # Hundreds of like calls are still matched with those the run makes anyway.
    outside = module(read=lambda: "real", note=lambda: "noted")
    read = Boundary(outside, "read", failures=[raises(Refused)])
    note = Boundary(outside, "note", failures=[raises(Refused)])

    def target() -> None:
        failed = False
        for _ in range(250):
            try:
                outside.read()
            except Refused:
                failed = True
        if failed:
            try:
                outside.note()
            except Refused:
                pass

    runs = cases(target, [read, note])

    # The note is failed after each, as it can fail in one way. The first led to
    # it, which was new.
    assert [failed_at(r) for r in runs] == [
        [],
        *([at] for at in range(250)),
        [0, 250],
        list(range(250)),
        *([at, 250] for at in range(1, 250)),
    ]


def test_a_case_gives_every_call_that_met_a_failure():
    # Reading fails each time, and the note saying so fails as well.
    outside = module(read=lambda n: n, note=lambda: "noted")
    gone = raises(Refused)
    lost = raises(TimeoutError)
    read = Boundary(outside, "read", failures=[gone])
    note = Boundary(outside, "note", failures=[lost])

    def target() -> None:
        try:
            outside.read(1)
        except Refused:
            try:
                outside.read(2)
            except Refused:
                try:
                    outside.note()
                except TimeoutError:
                    pass

    runs = cases(target, [read, note])

    assert [
        [(call.boundary, call.args, call.failure) for call in case.failed_calls]
        for case in runs
    ] == [
        [],
        [(read, (1,), gone)],
        [(read, (1,), gone), (read, (2,), gone)],
        [(read, (1,), gone), (read, (2,), gone), (note, (), lost)],
    ]


def test_a_result_has_the_type_the_target_returns():
    outside = module(read=lambda: 1)
    read = Boundary(outside, "read", failures=[])

    def target() -> int:
        return outside.read()

    async def waited() -> int:
        return outside.read()

    (plain,) = cases(target, [read])
    (run_here,) = cases(lambda: asyncio.run(waited()), [read])

    assert assert_type(plain.result, int) == 1
    assert assert_type(run_here.result, int) == 1


def test_every_short_row_of_calls_is_failed_one_at_a_time_in_every_way():
    outside = module(a=lambda: "ok", b=lambda: "ok")
    failures = [returns("bad", lambda: "bad"), returns("worse", lambda: "worse")]
    boundaries = [Boundary(outside, name, failures=failures) for name in "ab"]

    for length in range(1, 6):
        for row in itertools.product("ab", repeat=length):
            runs = [
                case.result
                for case in cases(
                    lambda row=row: tuple(getattr(outside, name)() for name in row),
                    boundaries,
                )
            ]

            # The row is the same whatever fails, so no failure brings about a
            # call, and one is failed along only with those to its boundary.
            alone = [
                tuple(way if at == each else "ok" for each in range(length))
                for at in range(length)
                for way in ("bad", "worse")
            ]
            together = [
                tuple("bad" if name == each else "ok" for name in row)
                for each in dict.fromkeys(row)
                if row.count(each) > 1
            ]
            assert runs == [("ok",) * length, *alone, *together], row


class Tools:
    """Calls of every kind, for code that reads their signatures."""

    def method(self, key: str) -> str:
        """Read by method."""
        return key

    async def awaited(self, key: str) -> str:
        """Read by awaiting."""
        return key

    async def streamed(self, key: str) -> AsyncIterator[str]:
        """Read as a stream."""
        yield key

    @staticmethod
    def static(key: str, *, limit: int = 1) -> str:
        """Read without an instance."""
        return key * limit

    @classmethod
    def of_class(cls, key: str) -> str:
        """Read by the class."""
        return key


@pytest.mark.parametrize("held_by", ["class", "instance"])
def test_a_replaced_call_reads_as_the_call_it_replaces(held_by: str):
    tools = Tools()
    names = ["method", "awaited", "streamed", "static", "of_class"]
    owner = Tools if held_by == "class" else tools

    def described() -> list[tuple[str, str | None, str]]:
        tools.method("a")
        calls = [getattr(tools, name) for name in names]
        return [(c.__name__, c.__doc__, str(inspect.signature(c))) for c in calls]

    unreplaced = described()
    boundaries = [Boundary(owner, name, failures=[]) for name in names]

    (run,) = cases(described, boundaries)

    assert run.result == unreplaced


class Settable:
    """A client whose call is a property that can be set."""

    def __init__(self) -> None:
        self._read = lambda: "real"

    @property
    def read(self) -> Callable[[], str]:
        return self._read

    @read.setter
    def read(self, read: Callable[[], str]) -> None:
        self._read = read


def test_a_call_an_instance_gives_by_a_property_is_put_back():
    client = Settable()
    held = client.read
    boundary = Boundary(client, "read", failures=[raises(Refused)])

    def target() -> str:
        try:
            return client.read()
        except Refused:
            return "refused"

    assert [r.result for r in cases(target, [boundary])] == ["real", "refused"]
    assert client.read is held


class Awaited:
    """A call that is an object, awaited like a function."""

    async def __call__(self) -> str:
        return "real"


@pytest.mark.parametrize("wrapped", [0, 1, 2])
def test_an_awaited_object_fails_where_it_is_awaited(wrapped: int):
    read: Callable[[], object] = Awaited()
    for _ in range(wrapped):
        read = functools.partial(read)
    outside = module(read=read)
    boundary = Boundary(outside, "read", failures=[raises(Refused)])

    async def target() -> str:
        reading = outside.read()
        try:
            return await cast("Awaitable[str]", reading)
        except Refused:
            return "refused"

    assert [r.result for r in cases(target, [boundary])] == ["real", "refused"]


class Parent:
    def read(self) -> str:
        return "real"


class Child(Parent):
    pass


@pytest.mark.parametrize("nearer", ["instance", "subclass"])
@pytest.mark.parametrize("nearer_first", [True, False])
def test_a_call_two_boundaries_can_reach_is_made_once_to_the_nearer(
    nearer: str, nearer_first: bool
):
    child, parent = Child(), Parent()
    wide = Boundary(Parent, "read", failures=[raises(Refused)])
    near = Boundary(
        child if nearer == "instance" else Child, "read", failures=[raises(Refused)]
    )

    def read(owner: Parent) -> str:
        try:
            return owner.read()
        except Refused:
            return "refused"

    runs = list(
        cases(
            lambda: [read(child), read(parent)],
            [near, wide] if nearer_first else [wide, near],
        )
    )

    assert [call.boundary for call in runs[0].calls] == [near, wide]
    assert [run.result for run in runs] == [
        ["real", "real"],
        ["refused", "real"],
        ["real", "refused"],
    ]
    assert "read" not in vars(child)
    assert "read" not in vars(Child)


class Shout:
    """A call that is an object."""

    def __call__(self, *said: str) -> str:
        return "!".join((*said, ""))


class Holder:
    """Holds calls that do not take the instance they are called on."""

    builtin = len
    kind = str
    held = Shout()


@pytest.mark.parametrize(
    ("name", "result"), [("builtin", 2), ("kind", "hi"), ("held", "hi!")]
)
def test_a_call_a_class_holds_without_binding_it_gets_no_instance(
    name: str, result: object
):
    before = vars(Holder)[name]
    boundary = Boundary(Holder, name, failures=[raises(Refused)])

    def target() -> object:
        try:
            return getattr(Holder(), name)("hi")
        except Refused:
            return "refused"

    runs = list(cases(target, [boundary]))

    assert [run.result for run in runs] == [result, "refused"]
    assert runs[0].calls[0].args == ("hi",)
    assert vars(Holder)[name] is before


def test_an_async_before_stops_the_runs_before_the_target_runs():
    outside = module(read=lambda: "real")
    ran: list[str] = []

    async def prepare() -> None:
        ran.append("before")

    preparing = prepare()

    def target() -> str:
        ran.append("target")
        return outside.read()

    with pytest.raises(TypeError, match="`before` gave a coroutine"):
        next(cases(target, [Boundary(outside, "read")], before=lambda: preparing))

    assert ran == []
    assert inspect.getcoroutinestate(preparing) == inspect.CORO_CLOSED


def test_two_boundaries_for_one_call_stop_the_runs_before_they_start():
    outside = module(read=lambda: "real")
    first = Boundary(outside, "read", failures=[raises(TimeoutError)])
    second = Boundary(outside, "read", failures=[raises(Refused)])
    started: list[str] = []

    with pytest.raises(ValueError, match="outside.read is given"):
        next(
            cases(
                lambda: started.append("target"),
                [first, second],
                before=lambda: started.append("before"),
            )
        )

    assert started == []
    assert outside.read() == "real"


def test_calling_only_boundaries_that_answer_stops_the_runs():
    # `read` only answers; `write`, the boundary that can fail, is never
    # called.
    outside = module(read=lambda: "real", write=lambda: None)
    read = Boundary(outside, "read")
    write = Boundary(outside, "write", failures=[raises(OSError)])

    with pytest.raises(NoBoundaryCalled) as caught:
        next(cases(lambda: outside.read(), [read, write]))

    assert str(caught.value).startswith(
        "The run with no call failing called none of outside.write."
    )


def test_a_run_that_ends_before_its_failing_call_stops_the_runs():
    # The first run reads twice; every later run reads once, then stops.
    reads = iter([2, 1, 1])
    outside = module(read=lambda: "real")
    read = Boundary(
        outside, "read", answer=lambda: "ok", failures=[returns("empty", lambda: "")]
    )

    def target() -> int:
        count = next(reads)
        for _ in range(count):
            outside.read()
        return count

    runs = cases(target, [read])
    next(runs)
    first = next(runs)

    with pytest.raises(RunsDiffer) as caught:
        next(runs)

    assert str(first) == "call #0 to outside.read() failing with empty"
    assert str(caught.value) == (
        "Call #1 was to outside.read in the run with no call failing,"
        " but the run meant to fail it with empty ended after 1 calls." + ADVICE
    )


def test_an_exception_from_a_run_that_strayed_is_the_cause_of_the_stop():
    runs = 0
    outside = module(read=lambda: "real")
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    def target() -> None:
        nonlocal runs
        runs += 1
        if runs > 1:
            raise RuntimeError("stopped before reading")
        outside.read()

    with pytest.raises(RunsDiffer) as caught:
        list(cases(target, [read]))

    assert str(caught.value) == (
        "Call #0 was to outside.read in the run with no call failing,"
        " but the run meant to fail it with Refused() ended after 0 calls." + ADVICE
    )
    assert isinstance(caught.value.__cause__, RuntimeError)


def test_a_boundary_that_cannot_be_replaced_leaves_the_others_as_they_were():
    outside = module(read=lambda: "real")
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[])
    misspelt = Boundary(outside, "raed", answer=lambda: "ok", failures=[])

    with pytest.raises(AttributeError):
        list(cases(lambda: outside.read(), [read, misspelt]))

    assert outside.read() == "real"


class Fixed:
    """A client that takes no attribute of its own."""

    __slots__ = ()

    def read(self) -> str:
        return "fixed"


def test_a_boundary_whose_owner_refuses_it_leaves_the_others_as_they_were():
    outside = module(read=lambda: "real")
    held = outside.read
    boundaries = [Boundary(outside, "read"), Boundary(Fixed(), "read")]

    with pytest.raises(AttributeError):
        next(cases(lambda: outside.read(), boundaries))

    assert outside.read is held


def test_a_stream_closes_its_answer_when_it_is_closed_or_fails():
    async def real() -> AsyncIterator[str]:
        yield "real"

    open_answers = 0

    async def answer() -> AsyncIterator[str]:
        nonlocal open_answers
        open_answers += 1
        try:
            for item in ("a", "b"):
                yield item
        finally:
            open_answers -= 1

    outside = module(events=real)
    events = Boundary(outside, "events", answer=answer, failures=[raises(Refused)])

    async def target() -> int:
        # Takes the first item only, then closes the stream; the answer is
        # checked here, while the loop runs, since the loop closes any
        # generator left open when it shuts down.
        stream = outside.events()
        try:
            await anext(stream)
        except Refused:
            pass
        await stream.aclose()
        return open_answers

    assert [(str(r), r.result) for r in cases(target, [events])] == [
        ("no call failing", 0),
        ("call #0 to outside.events() step 0 failing with Refused()", 0),
    ]


def test_the_calls_a_failure_brought_about_are_failed_as_well():
    outside = module(read=lambda: "real", log=lambda text: None)
    read = Boundary(outside, "read", answer=lambda: "data", failures=[raises(Refused)])
    log = Boundary(
        outside,
        "log",
        answer=lambda text: None,
        failures=[returns("lost", lambda: None)],
    )

    def target() -> str:
        try:
            got = outside.read()
        except Refused:
            outside.log("retrying")
            try:
                got = outside.read()
            except Refused:
                got = "gave up"
        outside.log("done")
        return got

    made = list(cases(target, [read, log]))

    first = "call #0 to outside.read() failing with Refused()"
    # The note and the second read come only from the failure, so they fail too;
    # the closing log is made either way, so it does not fail twice.
    assert [(str(r), r.result) for r in made] == [
        ("no call failing", "data"),
        (first, "data"),
        ("call #1 to outside.log('done') failing with lost", "data"),
        (f"{first}, then call #1 to outside.log('retrying') failing with lost", "data"),
        (f"{first}, then call #2 to outside.read() failing with Refused()", "gave up"),
    ]
    assert [met(r) for r in made] == [
        [None, None],
        ["Refused()", None, None, None],
        [None, "lost"],
        ["Refused()", "lost", None, None],
        ["Refused()", None, "Refused()", None],
    ]


def test_what_is_done_about_a_failure_of_what_was_done_about_one_is_failed_too():
    outside = module(**dict.fromkeys(("save", "undo", "tell", "log"), lambda: None))
    boundaries = [
        Boundary(outside, name, failures=[raises(Refused)])
        for name in ("save", "undo", "tell", "log")
    ]

    def target() -> str:
        for name in ("save", "undo", "tell", "log"):
            try:
                getattr(outside, name)()
            except Refused:
                continue
            return name
        return "nothing worked"

    def written_out() -> str:
        try:
            outside.save()
        except Refused:
            try:
                outside.undo()
            except Refused:
                try:
                    outside.tell()
                except Refused:
                    try:
                        outside.log()
                    except Refused:
                        return "nothing worked"
                    return "log"
                return "tell"
            return "undo"
        return "save"

    for code in (target, written_out):
        assert [(failed_at(r), r.result) for r in cases(code, boundaries)] == [
            ([], "save"),
            ([0], "undo"),
            ([0, 1], "tell"),
            ([0, 1, 2], "log"),
            ([0, 1, 2, 3], "nothing worked"),
        ]


def test_a_run_that_strays_before_its_second_failure_stops_the_runs():
    # The run failing one call retries; the run that was to fail the retry
    # does not make it.
    retries = iter([True, True, False])
    outside = module(read=lambda: "real")
    read = Boundary(outside, "read", answer=lambda: "ok", failures=[raises(Refused)])

    def target() -> None:
        retry = next(retries)
        try:
            outside.read()
        except Refused:
            if retry:
                outside.read()

    runs = cases(target, [read])
    next(runs)
    next(runs)

    with pytest.raises(RunsDiffer) as caught:
        next(runs)

    assert str(caught.value) == (
        "Call #1 was to outside.read in the run with call #0 to outside.read"
        " failing with Refused(), but the run meant to fail it with Refused()"
        " ended after 1 calls." + ADVICE
    )


def test_work_handed_to_a_thread_runs_one_at_a_time_in_the_order_handed():
    steps: list[tuple[str, int]] = []

    def read(n: int) -> int:
        steps.append(("start", n))
        time.sleep(0.01)
        steps.append(("end", n))
        return n

    outside = module(read=lambda n: n)
    boundary = Boundary(outside, "read", answer=read, failures=[raises(Refused)])

    async def target() -> list[int | str]:
        loop = asyncio.get_running_loop()

        async def one(n: int) -> int | str:
            try:
                if n == 1:
                    return await asyncio.to_thread(outside.read, n)
                return await loop.run_in_executor(None, outside.read, n)
            except Refused:
                return "refused"

        return await asyncio.gather(*(one(n) for n in range(1, 4)))

    runs = list(cases(target, [boundary]))

    assert [r.result for r in runs] == [
        [1, 2, 3],
        ["refused", 2, 3],
        [1, "refused", 3],
        [1, 2, "refused"],
        ["refused", "refused", "refused"],
    ]
    assert all([c.args for c in r.calls] == [(1,), (2,), (3,)] for r in runs)
    # Each piece of work ends before the next starts.
    assert all(
        steps[i : i + 2] == [("start", steps[i][1]), ("end", steps[i][1])]
        for i in range(0, len(steps), 2)
    )


def test_work_handed_to_a_thread_ends_before_the_loop_goes_on():
    steps: list[str] = []

    def read(n: int) -> int:
        time.sleep(0.01)
        steps.append(f"thread {n}")
        return n

    outside = module(read=lambda n: n, note=lambda: None)
    boundaries = [
        Boundary(outside, "read", answer=read, failures=[raises(Refused)]),
        Boundary(outside, "note", answer=lambda: steps.append("loop")),
    ]

    async def target() -> int | str:
        handed = asyncio.get_running_loop().run_in_executor(None, outside.read, 1)
        outside.note()
        try:
            return await handed
        except Refused:
            return "refused"

    runs = list(cases(target, boundaries))

    assert [[c.boundary.name for c in r.calls] for r in runs] == [["read", "note"]] * 2
    assert [r.result for r in runs] == [1, "refused"]
    assert steps == ["thread 1", "loop", "loop"]


def test_what_work_handed_to_a_thread_raises_comes_out_where_it_is_awaited():
    outside = module(read=lambda: "real")
    boundary = Boundary(outside, "read", failures=[raises(Refused)])

    async def target() -> str:
        handed = asyncio.get_running_loop().run_in_executor(None, outside.read)
        try:
            return await handed
        except Refused:
            return "refused"

    assert [r.result for r in cases(target, [boundary])] == ["real", "refused"]


def test_real_threads_run_handed_work_on_threads_of_their_own():
    threads: list[int] = []

    def read() -> str:
        threads.append(threading.get_ident())
        return "ok"

    outside = module(read=lambda: "real")
    boundary = Boundary(outside, "read", answer=read, failures=[])

    async def target() -> str:
        return await asyncio.to_thread(outside.read)

    runs = cases(target, [boundary], real_threads=True)

    assert [r.result for r in runs] == ["ok"]
    assert threading.get_ident() not in threads


def test_work_handed_by_a_loop_method_held_on_to_runs_one_at_a_time():
    threads: set[int] = set()
    outside = module(read=lambda: threads.add(threading.get_ident()))

    async def target() -> None:
        hand = asyncio.get_running_loop().run_in_executor
        await asyncio.gather(*(hand(None, outside.read) for _ in range(3)))

    list(cases(target, [Boundary(outside, "read")]))

    assert len(threads) == 1


@pytest.mark.parametrize("handed_first", [False, True])
def test_code_that_chooses_an_executor_for_its_loop_gets_that_one(handed_first: bool):
    outside = module(read=lambda: threading.current_thread().name)

    async def target() -> str:
        if handed_first:
            await asyncio.to_thread(outside.read)
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(thread_name_prefix="chosen"))
        await asyncio.to_thread(outside.read)
        return await asyncio.to_thread(outside.read)

    (case,) = cases(target, [Boundary(outside, "read")])

    assert case.result.startswith("chosen")


def test_a_boundary_with_no_answer_is_answered_by_what_it_replaced():
    async def real_lines() -> AsyncIterator[str]:
        yield "one"
        yield "two"

    client = Client()
    outside = module(lines=real_lines)
    on_instance = Boundary(client, "read", failures=[raises(Refused)])
    on_class = Boundary(Client, "fetch")
    stream = Boundary(outside, "lines")

    async def target() -> str:
        try:
            read = client.read()
        except Refused:
            read = "refused"
        lines = [line async for line in outside.lines()]
        return " ".join([read, await Client().fetch(), *lines])

    runs = cases(target, [on_instance, on_class, stream])

    assert [r.result for r in runs] == [
        "real real one two",
        "refused real one two",
    ]


@pytest.mark.parametrize("times", [2, 3, 50, 100])
def test_a_call_tried_again_is_failed_once_and_then_until_the_code_gives_up(times: int):
    outside = module(read=lambda: "real", log=lambda text: None)
    logged: list[str] = []
    read = Boundary(outside, "read", answer=lambda: "data", failures=[raises(Refused)])
    log = Boundary(outside, "log", answer=logged.append)

    def target() -> str:
        for _ in range(times):
            try:
                return outside.read()
            except Refused:
                outside.log("retrying")
        return "gave up"

    made = list(cases(target, [read, log]))

    assert [(str(r), r.result) for r in made] == [
        ("no call failing", "data"),
        ("call #0 to outside.read() failing with Refused()", "data"),
        ("call #0 to outside.read() failing with Refused() on every try", "gave up"),
    ]
    assert met(made[2]) == ["Refused()", None] * times
    # The log is answered every time; only the read keeps failing.
    assert logged == ["retrying"] * (1 + times)


def test_code_that_never_gives_up_gets_through_after_a_hundred_tries():
    outside = module(read=lambda: "data")
    read = Boundary(outside, "read", failures=[raises(Refused)])

    def target() -> str:
        while True:
            with contextlib.suppress(Refused):
                return outside.read()

    *_, last = cases(target, [read])

    assert last.result == "data"
    assert met(last) == ["Refused()"] * 100 + [None]
    assert str(last) == (
        "call #0 to outside.read() failing with Refused() on 100 tries, and let"
        " through after them"
    )


def test_each_of_some_things_is_given_up_on_while_the_others_get_through():
    """What they have in common tells the tries of one from those of another."""

    def save(name: str, *, into: str) -> None: ...

    outside = module(save=save)
    boundary = Boundary(outside, "save", failures=[raises(Refused)])

    def target() -> list[str]:
        saved = []
        for name in ("a", "b"):
            for _ in range(3):
                with contextlib.suppress(Refused):
                    outside.save(name, into="store")
                    saved.append(name)
                    break
        return saved

    assert [(failed_at(r), r.result) for r in cases(target, [boundary])] == [
        ([], ["a", "b"]),
        ([0], ["a", "b"]),
        ([1], ["a", "b"]),
        ([0, 1, 2], ["b"]),
        ([1, 2, 3], ["a"]),
        ([0, 1, 2, 3, 4, 5], []),
    ]


def test_tries_are_told_by_what_stays_the_same_in_their_arguments():
    """An object made anew in each run, a value that differs from try to try, and
    one that cannot be compared."""

    class Session:
        pass

    class Odd:
        def __eq__(self, other: object) -> bool:
            raise ValueError

        __hash__ = None

    sent: list[int] = []
    outside = module(send=lambda session, attempt, odd: sent.append(attempt))
    boundary = Boundary(outside, "send", failures=[raises(Refused)])

    def target() -> str:
        session = Session()
        for attempt in range(4):
            with contextlib.suppress(Refused):
                outside.send(session, attempt, Odd())
                return "sent"
        return "gave up"

    assert [r.result for r in cases(target, [boundary])] == ["sent", "sent", "gave up"]


def test_a_last_try_made_from_another_line_fails_with_those_before_it():
    """The arguments tell it. Another call to the boundary gets through."""
    outside = module(get=lambda url, *, timeout: url)
    boundary = Boundary(outside, "get", failures=[raises(Refused)])

    def fetched(url: str) -> str:
        for _ in range(2):
            with contextlib.suppress(Refused):
                return outside.get(url, timeout=5)
        return outside.get(url, timeout=5)

    def target() -> str:
        try:
            return fetched("page")
        except Refused:
            with contextlib.suppress(Refused):
                return outside.get("copy", timeout=5)
        return "nothing"

    assert [(failed_at(r), r.result) for r in cases(target, [boundary])] == [
        ([], "page"),
        ([0], "page"),
        ([0, 1, 2], "copy"),
        ([0, 1, 2, 3], "nothing"),
    ]


def test_a_call_with_no_arguments_from_another_line_is_not_another_try():
    """Nothing tells it from a call that has nothing to do with the failure."""
    outside = module(commit=lambda: None)
    boundary = Boundary(outside, "commit", failures=[raises(Refused)])

    def target() -> str:
        for _ in range(2):
            with contextlib.suppress(Refused):
                outside.commit()
                break
        with contextlib.suppress(Refused):
            outside.commit()
            return "done"
        return "gave up"

    tried = [failed_at(r) for r in cases(target, [boundary])]

    assert [0, 1] in tried


def test_a_call_a_library_tries_again_is_failed_until_it_gives_up():
    """The lines of a library, here one of Python's, are no path of the code."""
    outside = module(read=lambda nth: "data")
    boundary = Boundary(outside, "read", failures=[returns("503", lambda: None)])

    def target() -> object:
        return next(filter(None, map(outside.read, range(3))), "gave up")

    results = [r.result for r in cases(target, [boundary])]

    assert results == ["data", "data", "gave up"]


def test_a_clean_up_that_is_tried_again_is_failed_until_the_code_gives_up():
    outside = module(save=lambda: None, undo=lambda: None)
    boundaries = [
        Boundary(outside, name, failures=[raises(Refused)]) for name in ("save", "undo")
    ]

    def tried(call: Callable[[], object]) -> bool:
        for _ in range(3):
            with contextlib.suppress(Refused):
                call()
                return True
        return False

    def target() -> str:
        if tried(lambda: outside.save()):
            return "saved"
        return "undone" if tried(lambda: outside.undo()) else "left behind"

    assert [(failed_at(r), r.result) for r in cases(target, boundaries)] == [
        ([], "saved"),
        ([0], "saved"),
        ([0, 1, 2], "undone"),
        ([0, 1, 2, 3], "undone"),
        ([0, 1, 2, 3, 4, 5], "left behind"),
    ]


def test_a_stream_opened_again_fails_at_the_same_step_until_the_code_gives_up():
    async def lines() -> AsyncIterator[str]:
        yield "one"
        yield "two"

    outside = module(lines=lines)
    boundary = Boundary(outside, "lines", failures=[raises(Refused)])

    async def target() -> object:
        for _ in range(3):
            with contextlib.suppress(Refused):
                return [line async for line in outside.lines()]
        return "gave up"

    given_up = [case for case in cases(target, [boundary]) if case.result == "gave up"]

    assert [
        [call.step for call in case.failed_calls]
        for case in given_up
        if len({call.step for call in case.failed_calls}) == 1
    ] == [[0, 0, 0], [1, 1, 1], [2, 2, 2]]


def test_an_answered_failure_does_what_was_asked_before_failing():
    sent: list[str] = []
    outside = module(send=sent.append)
    send = Boundary(
        outside,
        "send",
        failures=[
            raises(TimeoutError),
            raises(TimeoutError, answered=True),
        ],
    )

    def target() -> str:
        for _ in range(3):
            try:
                outside.send("hi")
            except TimeoutError:
                continue
            return "sent"
        return "gave up"

    runs = []
    for case in cases(target, [send], before=sent.clear):
        runs.append((str(case), case.result, list(sent)))

    assert runs == [
        ("no call failing", "sent", ["hi"]),
        ("call #0 to outside.send('hi') failing with TimeoutError()", "sent", ["hi"]),
        (
            "call #0 to outside.send('hi') failing with TimeoutError() after answering",
            "sent",
            ["hi", "hi"],
        ),
        (
            "call #0 to outside.send('hi') failing with TimeoutError() on every try",
            "gave up",
            [],
        ),
        (
            (
                "call #0 to outside.send('hi') failing with TimeoutError()"
                " after answering on every try"
            ),
            "gave up",
            ["hi", "hi", "hi"],
        ),
    ]


@pytest.mark.parametrize(
    "make", [raises, lambda make, **how: returns("503", make, **how)]
)
@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("made", [False, True])
def test_a_failure_changed_with_replace_is_told_like_one_made_that_way(
    make: Callable[..., Failure],
    made: bool,
    answered: bool,
):
    def told(failure: Failure) -> list[str]:
        outside = module(send=lambda: "ok")

        def target() -> None:
            with contextlib.suppress(TimeoutError):
                outside.send()

        send = Boundary(outside, "send", failures=[failure])
        return [str(case) for case in cases(target, [send])]

    first = make(TimeoutError, answered=made)

    changed = replace(first, answered=answered)

    assert told(changed) == told(make(TimeoutError, answered=answered))


def test_an_answered_failure_of_an_async_call_waits_for_its_answer():
    sent: list[str] = []

    async def send(text: str) -> str:
        await asyncio.sleep(0)
        sent.append(text)
        return "ok"

    outside = module(send=send)
    boundary = Boundary(
        outside,
        "send",
        failures=[returns("refused", lambda: "refused", answered=True)],
    )

    async def target() -> str:
        return await outside.send("hi")

    runs = []
    for case in cases(target, [boundary], before=sent.clear):
        runs.append((str(case), case.result, list(sent)))

    assert runs == [
        ("no call failing", "ok", ["hi"]),
        (
            "call #0 to outside.send('hi') failing with refused after answering",
            "refused",
            ["hi"],
        ),
    ]


def test_a_case_given_as_an_assertion_message_names_its_run():
    outside = module(read=lambda: "real")
    read = Boundary(
        outside, "read", answer=lambda: "ok", failures=[returns("empty", lambda: "")]
    )
    failing = list(cases(lambda: outside.read(), [read]))[1]

    with pytest.raises(AssertionError) as caught:
        assert failing.result == "ok", failing

    assert str(caught.value).startswith(
        "call #0 to outside.read() failing with empty\n"
    )
