"""The runs `run` makes, and what each patch leaves behind."""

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
from types import MethodType, ModuleType
from typing import assert_type, cast

import pytest

from footfault import (
    Call,
    Failure,
    InconsistentCallsError,
    NoCallToFailError,
    Patch,
    Result,
    run,
)


def step_of(call: Call) -> int | None:
    """Which step of a stream a call is, as its text says."""
    said = re.search(r" step (\d+)$", str(call))
    return None if said is None else int(said[1])


class Refused(Exception):
    pass


class Lost(Exception):
    pass


def met(result: Result) -> list[str | None]:
    """The label of the failure each call of a run met, None where none."""
    return [None if c.failure is None else c.failure.label for c in result.calls()]


def failed_at(result: Result) -> list[int]:
    """The positions of the calls a run failed."""
    return [at for at, call in enumerate(result.calls()) if call.failure is not None]


def module(**functions: object) -> ModuleType:
    """A module standing for the outside world, holding `functions`."""
    outside = ModuleType("outside")
    outside.__dict__.update(functions)
    return outside


def test_each_call_fails_alone_in_every_way_and_then_with_those_like_it():
    outside = module(read=lambda key: "real", write=lambda key: None)
    read = Patch(
        outside.read,
        fake=lambda key: key.upper(),
        failures=[
            Failure(Refused),
            Failure("", label="empty"),
        ],
    )
    write = Patch(
        outside.write,
        fake=lambda key: True,
        failures=[Failure(False, label="not written")],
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

    runs = list(run(target, [read, write]))

    assert [(str(r), r.return_value) for r in runs] == [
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
    assert [(c.args, c.kwargs) for c in runs[0].calls()] == [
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
    assert [replace(r.failed_calls()[0], failure=None) for r in runs[1:]] == [
        runs[0].calls()[failed_at(r)[0]] for r in runs[1:]
    ]
    assert runs[0].failed_calls() == []
    # Every run leaves the real functions in place.
    assert outside.read("x") == "real"


def test_before_runs_ahead_of_every_run():
    outside = module(read=lambda: "real")
    seen: list[str] = []
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    def target() -> None:
        seen.append("target")
        try:
            outside.read()
        except Refused:
            pass

    list(run(target, [read], reset=[lambda: seen.append("before")]))

    assert seen == ["before", "target", "before", "target"]


def test_a_function_of_reset_calls_the_real_ones():
    outside = module(read=lambda: "real")
    seen: list[object] = []
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    def target() -> None:
        try:
            seen.append(outside.read())
        except Refused:
            seen.append("refused")

    runs = list(run(target, [read], reset=[lambda: seen.append(outside.read())]))

    assert seen == ["real", "ok", "real", "refused"]
    assert [len(result.calls()) for result in runs] == [1, 1]


def test_async_patches_and_targets_run_on_an_event_loop():
    async def real(key: str) -> str:
        return "real"

    async def answer(key: str) -> str:
        await asyncio.sleep(0)
        return key.upper()

    outside = module(read=real)
    read = Patch(
        outside.read,
        fake=answer,
        failures=[
            Failure(Refused),
            Failure("", label="empty"),
        ],
    )

    async def target() -> list[str]:
        got = []
        for key in ("a", "b"):
            try:
                got.append(await outside.read(key))
            except Refused:
                got.append("refused")
        return got

    runs = list(run(target, [read]))

    assert [r.return_value for r in runs] == [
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
    read = Patch(client.read, fake=lambda: "ok", failures=[Failure(Refused)])
    fetch = Patch(client.fetch, fake=lambda: "ok", failures=[])

    async def target() -> str:
        try:
            return client.read() + await client.fetch()
        except Refused:
            return "refused"

    assert [r.return_value for r in run(target, [read, fetch])] == [
        "okok",
        "refused",
    ]
    assert vars(client) == {}
    assert client.read() == "real"


def test_a_method_on_a_class_is_put_back_as_it_was():
    original = Client.read
    read = Patch(Client.read, fake=lambda self: "ok", failures=[])

    assert [r.return_value for r in run(lambda: Client().read(), [read])] == ["ok"]
    assert Client.read is original
    assert str(read) == "Client.read"


def test_each_step_of_a_stream_is_a_call_and_fails_on_its_own():
    async def real() -> AsyncIterator[str]:
        yield "real"

    async def answer() -> AsyncIterator[str]:
        for item in ("a", "b"):
            yield item

    outside = module(events=real)
    events = Patch(
        outside.events,
        fake=answer,
        failures=[
            Failure(Refused),
            Failure("?", label="garbled"),
        ],
    )

    async def target() -> list[str]:
        got = []
        try:
            async for item in outside.events():
                got.append(item)
        except Refused:
            got.append("refused")
        return got

    runs = list(run(target, [events]))

    assert [(str(r), r.return_value) for r in runs] == [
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
    events = Patch(outside.events, fake=lambda: ["a"], failures=[])

    async def target() -> list[str]:
        return [item async for item in outside.events()]

    with pytest.raises(TypeError, match="not async iterable"):
        list(run(target, [events]))


def test_an_escaping_exception_names_the_failing_call():
    outside = module(read=lambda: "real")
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    with pytest.raises(Refused) as caught:
        list(run(lambda: outside.read(), [read]))

    said, made, after = caught.value.__notes__
    assert said == "footfault: call #0 to outside.read() failing with Refused()"
    assert re.fullmatch(
        r"footfault: call #0 was made at \S*test_runs.py:\d+ in <lambda>", made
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
    patch = Patch(client.read, failures=[Failure(Refused)])

    def target() -> str:
        try:
            return client.read()
        except Refused:
            return "refused"

    assert [r.return_value for r in run(target, [patch])] == ["real", "refused"]
    assert client.read is held


class Branch(Client):
    """A client that inherits its static and class methods."""


def test_a_static_or_class_method_is_called_and_put_back_as_one():
    held = (vars(Client)["connect"], vars(Client)["default"])
    connect = Patch(Client.connect, failures=[Failure(Refused)])
    default = Patch(Client.default, failures=[Failure(Refused)])
    named = Patch(
        Branch.default,
        fake=lambda cls: cls.__name__,
        failures=[Failure(Refused)],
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

    runs = list(run(target, [connect, default, named]))

    assert runs[0].return_value == ["real", "real", "real", "real", "Branch"]
    assert [r.return_value for r in runs[1:]] == [
        ["refused", "real", "real", "real", "Branch"],
        ["real", "refused", "real", "real", "Branch"],
        ["real", "real", "refused", "real", "Branch"],
        ["real", "real", "real", "refused", "Branch"],
        ["real", "real", "real", "real", "refused"],
        ["refused", "refused", "real", "real", "Branch"],
        ["real", "real", "refused", "refused", "Branch"],
    ]
    # A class method is given the class it is called on.
    assert [c.args for c in runs[0].calls()] == [
        (),
        (),
        (Client,),
        (Client,),
        (Branch,),
    ]
    assert "default" not in vars(Branch)
    assert (vars(Client)["connect"], vars(Client)["default"]) == held
    assert Client().connect() == "real"
    assert Client.default() == "real"


ADVICE = (
    " Each run must make the same calls in the same order up to the call it"
    " fails: put back with `reset` what an earlier run left behind, and run work"
    " handed to threads one at a time."
)


def test_a_run_that_makes_another_call_where_it_was_to_fail_one_stops_the_runs():
    # The first run looks a name up and keeps it; later runs only read.
    names: dict[str, str] = {}
    outside = module(look_up=lambda: "real", read=lambda: "real")
    look_up = Patch(
        outside.look_up,
        fake=lambda: "Ann",
        failures=[Failure(Refused)],
    )
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    def target() -> str:
        if "me" not in names:
            names["me"] = outside.look_up()
        return outside.read()

    runs = run(target, [look_up, read])
    next(runs)

    with pytest.raises(InconsistentCallsError) as caught:
        next(runs)

    assert str(caught.value) == (
        "Call #0 was to outside.look_up in the run with no call failing,"
        " but to outside.read in the run meant to fail it with Refused()." + ADVICE
    )
    assert outside.read() == "real"


LOOK_UP = (
    "The code under test may reach another function, or keep this one where it is"
    " not replaced: in a variable, a container, a default argument, or a `partial`"
    " made before the run."
)


def test_a_run_that_calls_another_function_of_the_same_name_says_it_is_another():
    # Two objects alike, each the owner of one patch; the target picks
    # one by how many runs have gone.
    first, second = module(read=lambda: "real"), module(read=lambda: "real")
    patches = [
        Patch(first.read, failures=[Failure(Refused)]),
        Patch(second.read),
    ]
    picked = itertools.cycle([first, second])

    def target() -> str:
        return next(picked).read()

    runs = run(target, patches)
    next(runs)

    with pytest.raises(InconsistentCallsError) as caught:
        next(runs)

    assert str(caught.value) == (
        "Call #0 was to outside.read in the run with no call failing, but to"
        " another function named outside.read in the run meant to fail it with"
        " Refused()." + ADVICE
    )


class Answering:
    def __call__(self) -> str:
        return "real"


@pytest.mark.parametrize("of_class", [False, True])
def test_only_a_special_method_of_an_instance_is_told_to_be_given_from_its_class(
    of_class: bool,
):
    called = Answering()
    call = Answering.__call__ if of_class else called.__call__
    patch = Patch(call, failures=[Failure(Refused)])

    # Got before the runs, so none of them reaches a stand-in.
    taken = Answering.__call__

    with pytest.raises(NoCallToFailError) as caught:
        next(run(lambda: taken(called), [patch]))

    advice = (
        LOOK_UP
        if of_class
        else "Python looks `__call__` up on the class of an object it calls it for,"
        " so give `Answering.__call__`."
    )
    assert str(caught.value) == (
        f"The run with no call failing called none of Answering.__call__. {advice}"
    )


class Hiding:
    def __read(self) -> str:
        return "real"

    def read(self) -> str:
        return self.__read()

    def itself(self) -> MethodType:
        return cast("MethodType", self.__read)


def test_a_call_named_with_two_underscores_is_replaced_where_python_keeps_it():
    hiding = Hiding()
    given = [hiding.itself(), Hiding.itself(hiding).__func__]

    def target() -> str:
        try:
            return hiding.read()
        except Refused:
            return "refused"

    for call in given:
        runs = list(run(target, [Patch(call, failures=[Failure(Refused)])]))
        assert [result.return_value for result in runs] == ["real", "refused"]
        assert str(runs[0].calls()[0]).partition("(")[0] == "Hiding._Hiding__read"


def test_runs_that_are_never_taken_warn_where_they_were_made():
    outside = module(read=lambda: "real")
    patches = [Patch(outside.read, failures=[Failure(OSError)])]

    with pytest.warns(RuntimeWarning, match="never taken, so nothing ran") as caught:
        run(outside.read, patches)

    (warning,) = caught
    assert warning.filename == __file__
    assert linecache.getline(__file__, warning.lineno).strip() == (
        "run(outside.read, patches)"
    )


@pytest.mark.filterwarnings("error")
def test_runs_that_are_left_after_the_first_do_not_warn():
    outside = module(read=lambda: "real")
    runs = run(lambda: outside.read(), [Patch(outside.read)])

    with warnings.catch_warnings(record=True) as caught:
        assert next(runs).return_value == "real"
        del runs

    assert caught == []


def test_a_target_that_gives_a_generator_is_told_to_take_its_items():
    outside = module(read=lambda: "real")
    patch = Patch(outside.read, failures=[Failure(OSError)])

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
        with pytest.raises(NoCallToFailError) as caught:
            next(run(target, [patch]))
        assert str(caught.value) == expected


def test_no_patch_at_all_leaves_nothing_to_fail():
    with pytest.raises(NoCallToFailError, match=r"^No patch is given, so there is"):
        next(run(lambda: None, []))


def test_what_before_raises_names_the_run_it_was_to_start():
    outside = module(read=lambda: "real")
    patch = Patch(outside.read, failures=[Failure(Refused)])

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
    for failing, result in enumerate(named):
        made = [0]

        def before(made: list[int] = made, failing: int = failing) -> None:
            if made[0] == failing:
                raise OSError
            made[0] += 1

        with pytest.raises(OSError) as caught:
            list(run(target, [patch], reset=[before]))

        assert caught.value.__notes__ == [
            f"footfault: in `reset`, ahead of the run with {result}"
        ]


def test_patched_calls_the_code_goes_past_stop_the_runs():
    # The code took `read` from the module before the runs, as
    # `from outside import read` does, so replacing it there misses it.
    outside = module(read=lambda: "real", write=lambda: None)
    write = Patch(outside.write)
    read = Patch(outside.read, failures=[Failure(OSError)])
    taken = outside.read

    with pytest.raises(NoCallToFailError) as caught:
        next(run(lambda: taken(), [read, write]))

    assert str(caught.value) == (
        "The run with no call failing called none of outside.read,"
        " outside.write. " + LOOK_UP
    )
    assert outside.read() == "real"


def test_a_target_that_is_the_call_itself_is_told_to_look_it_up_as_it_runs():
    outside = module(read=lambda: "real")
    read = Patch(outside.read, failures=[Failure(OSError)])

    with pytest.raises(NoCallToFailError) as caught:
        next(run(outside.read, [read]))

    assert str(caught.value) == (
        "The run with no call failing called none of outside.read. The target"
        " is outside.read itself, got before the run replaced it: have the"
        " target look it up as it runs, as `lambda: owner.read()` does."
    )


def test_a_run_that_makes_another_call_where_it_was_to_fail_one_fails_neither():
    # The first run reads; every later run writes in its place.
    runs_made: list[int] = []
    failed: list[str] = []
    outside = module(read=lambda: "real", write=lambda: "real")

    def refuse() -> str:
        failed.append("read")
        raise Refused

    gone = Failure(refuse, label="gone")
    read = Patch(outside.read, failures=[gone])
    write = Patch(outside.write, failures=[])

    def target() -> str:
        try:
            if len(runs_made) == 1:
                return outside.read()
            return outside.write() + outside.write()
        except Refused:
            return "refused"

    runs = run(target, [read, write], reset=[lambda: runs_made.append(1)])

    with pytest.raises(InconsistentCallsError):
        list(runs)

    assert failed == []


def test_a_failing_step_of_a_stream_takes_its_item_from_the_answer_first():
    made: list[str] = []

    async def lines() -> AsyncIterator[str]:
        for line in ("one", "two"):
            made.append(line)
            yield line

    outside = module(lines=lines)
    patch = Patch(outside.lines, failures=[Failure(Refused)])

    async def target() -> list[str] | str:
        try:
            return [line async for line in outside.lines()]
        except Refused:
            return "refused"

    made_by_run = []
    for _ in run(target, [patch], reset=[made.clear]):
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
    failures = [
        Failure(TimeoutError),
        Failure(ConnectionError),
    ]
    patch = Patch(outside.read, failures=failures)

    def search() -> list[str] | str:
        found = []
        for store in ("a", "b"):
            try:
                found.append(outside.read(store))
            except OSError:
                pass
        return found or "all failed"

    runs = list(run(search, [patch]))

    # Searching "b" is not brought about by "a" failing: it is searched anyway.
    # No two fail in ways of their own.
    assert [(failed_at(r), r.failures(), r.return_value) for r in runs] == [
        ([], [], ["a", "b"]),
        ([0], failures[:1], ["b"]),
        ([0], failures[1:], ["b"]),
        ([1], failures[:1], ["a"]),
        ([1], failures[1:], ["a"]),
        ([0, 1], failures[:1] * 2, "all failed"),
        ([0, 1], failures[1:] * 2, "all failed"),
    ]


def test_a_call_holds_the_arguments_themselves_as_the_code_leaves_them():
    outside = module(write=lambda data: None)
    patch = Patch(outside.write, failures=[])

    def target() -> None:
        data = {"status": "pending"}
        outside.write(data)
        data["status"] = "done"

    (result,) = run(target, [patch])

    assert result.calls()[0].args == ({"status": "done"},)


def test_changing_a_run_leaves_the_runs_still_to_come_as_planned():
    outside = module(read=lambda: "real", note=lambda: "noted")
    read = Patch(outside.read, failures=[Failure(Refused)])
    note = Patch(outside.note, failures=[Failure(Refused)])

    def target() -> str:
        try:
            return outside.read()
        except Refused:
            try:
                return outside.note()
            except Refused:
                return "refused"

    planned = []
    for result in run(target, [read, note]):
        planned.append(failed_at(result))
        result.calls().clear()
        result.failures().clear()

    assert planned == [[], [0], [0, 1]]


def test_a_run_started_while_another_is_going_on_is_refused():
    outside = module(read=lambda: "real")
    inner = Patch(outside.read, fake=lambda: "inner", failures=[])
    outer = Patch(outside.read, fake=lambda: "outer", failures=[])
    started: list[str] = []

    def nested() -> str:
        next(
            run(
                lambda: outside.read(),
                [inner],
                reset=[lambda: started.append("inner")],
            )
        )
        return outside.read()

    with pytest.raises(RuntimeError, match="Another run of `run`"):
        list(run(nested, [outer]))

    assert started == []
    assert outside.read() == "real"
    assert [r.return_value for r in run(lambda: outside.read(), [inner])] == ["inner"]


def test_a_failure_made_directly_fails_one_call_and_is_not_answered_first():
    answered: list[int] = []

    def read(n: int) -> int:
        answered.append(n)
        return n

    def refuse(_: int) -> int:
        raise Refused

    outside = module(read=read)
    refused = Failure(refuse, label="refused")
    patch = Patch(outside.read, failures=[refused])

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
    for result in run(target, [patch], reset=[answered.clear]):
        answered_by_run.append(list(answered))
        results.append(result.return_value)

    assert results == [[1, 2], ["refused", 2], [1, "refused"], ["refused"] * 2]
    assert answered_by_run == [[1, 2], [2], [1], []]


def test_a_long_run_tells_the_note_a_failure_brought_about_from_its_other_calls():
    # Hundreds of like calls are still matched with those the run makes anyway.
    outside = module(read=lambda: "real", note=lambda: "noted")
    read = Patch(outside.read, failures=[Failure(Refused)])
    note = Patch(outside.note, failures=[Failure(Refused)])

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

    runs = run(target, [read, note])

    # The note is failed after each, as it can fail in one way. The first led to
    # it, which was new.
    assert [failed_at(r) for r in runs] == [
        [],
        *([at] for at in range(250)),
        [0, 250],
        list(range(250)),
        *([at, 250] for at in range(1, 250)),
    ]


def test_a_run_gives_every_call_that_met_a_failure():
    # Reading fails each time, and the note saying so fails as well.
    outside = module(read=lambda n: n, note=lambda: "noted")
    gone = Failure(Refused)
    lost = Failure(TimeoutError)
    read = Patch(outside.read, failures=[gone])
    note = Patch(outside.note, failures=[lost])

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

    runs = run(target, [read, note])

    assert [
        [(call.function, call.args, call.failure) for call in result.failed_calls()]
        for result in runs
    ] == [
        [],
        [(outside.read, (1,), gone)],
        [(outside.read, (1,), gone), (outside.read, (2,), gone)],
        [
            (outside.read, (1,), gone),
            (outside.read, (2,), gone),
            (outside.note, (), lost),
        ],
    ]


def test_a_result_has_the_type_the_target_returns():
    outside = module(read=lambda: 1)
    read = Patch(outside.read, failures=[])

    def target() -> int:
        return outside.read()

    async def waited() -> int:
        return outside.read()

    (plain,) = run(target, [read])
    (run_here,) = run(lambda: asyncio.run(waited()), [read])

    assert assert_type(plain.return_value, int) == 1
    assert assert_type(run_here.return_value, int) == 1


def test_every_short_row_of_calls_is_failed_one_at_a_time_in_every_way():
    outside = module(a=lambda: "ok", b=lambda: "ok")
    failures = [
        Failure("bad", label="bad"),
        Failure("worse", label="worse"),
    ]
    patches = [Patch(getattr(outside, name), failures=failures) for name in "ab"]

    for length in range(1, 6):
        for row in itertools.product("ab", repeat=length):
            runs = [
                result.return_value
                for result in run(
                    lambda row=row: tuple(getattr(outside, name)() for name in row),
                    patches,
                )
            ]

            # The row is the same whatever fails, so no failure brings about a
            # call, and one is failed along only with those to its patch.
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
    patches = [Patch(getattr(owner, name), failures=[]) for name in names]

    (result,) = run(described, patches)

    assert result.return_value == unreplaced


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
    patch = Patch(client.read, failures=[Failure(Refused)])

    def target() -> str:
        try:
            return client.read()
        except Refused:
            return "refused"

    assert [r.return_value for r in run(target, [patch])] == ["real", "refused"]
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
    patch = Patch(outside.read, failures=[Failure(Refused)])

    async def target() -> str:
        reading = outside.read()
        try:
            return await cast("Awaitable[str]", reading)
        except Refused:
            return "refused"

    assert [r.return_value for r in run(target, [patch])] == ["real", "refused"]


class Parent:
    def read(self) -> str:
        return "real"


class Child(Parent):
    pass


def test_a_method_is_replaced_where_it_is_defined_also_if_given_by_a_subclass():
    patch = Patch(Child.read, failures=[Failure(Refused)])

    def target() -> str:
        try:
            return Parent().read()
        except Refused:
            return "refused"

    runs = list(run(target, [patch]))

    assert [result.return_value for result in runs] == ["real", "refused"]
    assert str(patch) == "Parent.read"


@pytest.mark.parametrize("nearer_first", [True, False])
def test_a_call_two_patches_can_reach_is_made_once_to_the_nearer(
    nearer_first: bool,
):
    child, parent = Child(), Parent()
    wide = Patch(Parent.read, failures=[Failure(Refused)])
    near = Patch(child.read, failures=[Failure(Refused)])

    def read(owner: Parent) -> str:
        try:
            return owner.read()
        except Refused:
            return "refused"

    runs = list(
        run(
            lambda: [read(child), read(parent)],
            [near, wide] if nearer_first else [wide, near],
        )
    )

    assert [call.function for call in runs[0].calls()] == [near.function, wide.function]
    assert [result.return_value for result in runs] == [
        ["real", "real"],
        ["refused", "real"],
        ["real", "refused"],
    ]
    assert "read" not in vars(child)
    assert "read" not in vars(Child)


class Loud:
    """A call that is a class."""

    def __init__(self, said: str) -> None:
        self.said = said.upper()

    def __eq__(self, other: object) -> bool:
        return self.said == other

    __hash__ = None


class Shout:
    """A call that is an object."""

    def __call__(self, *said: str) -> str:
        return "!".join((*said, ""))


class Holder:
    """Holds calls that do not take the instance they are called on."""

    builtin = len
    kind = Loud
    held = Shout()


@pytest.mark.parametrize(
    ("name", "result"), [("builtin", 2), ("kind", "HI"), ("held", "hi!")]
)
def test_a_call_a_class_holds_without_binding_it_gets_no_instance(
    name: str, result: object
):
    before = vars(Holder)[name]
    patch = Patch(getattr(Holder, name), failures=[Failure(Refused)])

    def target() -> object:
        try:
            return getattr(Holder(), name)("hi")
        except Refused:
            return "refused"

    runs = list(run(target, [patch]))

    assert [result.return_value for result in runs] == [result, "refused"]
    assert runs[0].calls()[0].args == ("hi",)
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

    with pytest.raises(TypeError, match="A function of `reset` gave a coroutine"):
        next(run(target, [Patch(outside.read)], reset=[lambda: preparing]))

    assert ran == []
    assert inspect.getcoroutinestate(preparing) == inspect.CORO_CLOSED


def test_two_patches_for_one_call_stop_the_runs_before_they_start():
    outside = module(read=lambda: "real")
    first = Patch(outside.read, failures=[Failure(TimeoutError)])
    second = Patch(outside.read, failures=[Failure(Refused)])
    started: list[str] = []

    with pytest.raises(ValueError, match="outside.read is patched more than once"):
        next(
            run(
                lambda: started.append("target"),
                [first, second],
                reset=[lambda: started.append("before")],
            )
        )

    assert started == []
    assert outside.read() == "real"


def test_calling_only_patches_that_answer_stops_the_runs():
    # `read` only answers; `write`, the patch that can fail, is never
    # called.
    outside = module(read=lambda: "real", write=lambda: None)
    read = Patch(outside.read)
    write = Patch(outside.write, failures=[Failure(OSError)])

    with pytest.raises(NoCallToFailError) as caught:
        next(run(lambda: outside.read(), [read, write]))

    assert str(caught.value).startswith(
        "The run with no call failing called none of outside.write."
    )


def test_a_run_that_ends_before_its_failing_call_stops_the_runs():
    # The first run reads twice; every later run reads once, then stops.
    reads = iter([2, 1, 1])
    outside = module(read=lambda: "real")
    read = Patch(
        outside.read,
        fake=lambda: "ok",
        failures=[Failure("", label="empty")],
    )

    def target() -> int:
        count = next(reads)
        for _ in range(count):
            outside.read()
        return count

    runs = run(target, [read])
    next(runs)
    first = next(runs)

    with pytest.raises(InconsistentCallsError) as caught:
        next(runs)

    assert str(first) == "call #0 to outside.read() failing with empty"
    assert str(caught.value) == (
        "Call #1 was to outside.read in the run with no call failing,"
        " but the run meant to fail it with empty ended after 1 calls." + ADVICE
    )


def test_an_exception_from_a_run_that_strayed_is_the_cause_of_the_stop():
    runs = 0
    outside = module(read=lambda: "real")
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    def target() -> None:
        nonlocal runs
        runs += 1
        if runs > 1:
            raise RuntimeError("stopped before reading")
        outside.read()

    with pytest.raises(InconsistentCallsError) as caught:
        list(run(target, [read]))

    assert str(caught.value) == (
        "Call #0 was to outside.read in the run with no call failing,"
        " but the run meant to fail it with Refused() ended after 0 calls." + ADVICE
    )
    assert isinstance(caught.value.__cause__, RuntimeError)


class Fixed:
    """A client that takes no attribute of its own."""

    __slots__ = ()

    def read(self) -> str:
        return "fixed"


def test_a_patch_whose_owner_refuses_it_leaves_the_others_as_they_were():
    outside = module(read=lambda: "real")
    held = outside.read
    patches = [Patch(outside.read), Patch(Fixed().read)]

    with pytest.raises(AttributeError):
        next(run(lambda: outside.read(), patches))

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
    events = Patch(outside.events, fake=answer, failures=[Failure(Refused)])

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

    assert [(str(r), r.return_value) for r in run(target, [events])] == [
        ("no call failing", 0),
        ("call #0 to outside.events() step 0 failing with Refused()", 0),
    ]


def test_the_calls_a_failure_brought_about_are_failed_as_well():
    outside = module(read=lambda: "real", log=lambda text: None)
    read = Patch(outside.read, fake=lambda: "data", failures=[Failure(Refused)])
    log = Patch(
        outside.log,
        fake=lambda text: None,
        failures=[Failure(None, label="lost")],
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

    made = list(run(target, [read, log]))

    first = "call #0 to outside.read() failing with Refused()"
    # The note and the second read come only from the failure, so they fail too;
    # the closing log is made either way, so it does not fail twice.
    assert [(str(r), r.return_value) for r in made] == [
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
    outside = module(
        save=lambda: None, undo=lambda: None, tell=lambda: None, log=lambda: None
    )
    patches = [
        Patch(getattr(outside, name), failures=[Failure(Refused)])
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
        assert [(failed_at(r), r.return_value) for r in run(code, patches)] == [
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
    read = Patch(outside.read, fake=lambda: "ok", failures=[Failure(Refused)])

    def target() -> None:
        retry = next(retries)
        try:
            outside.read()
        except Refused:
            if retry:
                outside.read()

    runs = run(target, [read])
    next(runs)
    next(runs)

    with pytest.raises(InconsistentCallsError) as caught:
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
    patch = Patch(outside.read, fake=read, failures=[Failure(Refused)])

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

    runs = list(run(target, [patch]))

    assert [r.return_value for r in runs] == [
        [1, 2, 3],
        ["refused", 2, 3],
        [1, "refused", 3],
        [1, 2, "refused"],
        ["refused", "refused", "refused"],
    ]
    assert all([c.args for c in r.calls()] == [(1,), (2,), (3,)] for r in runs)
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
    patches = [
        Patch(outside.read, fake=read, failures=[Failure(Refused)]),
        Patch(outside.note, fake=lambda: steps.append("loop")),
    ]

    async def target() -> int | str:
        handed = asyncio.get_running_loop().run_in_executor(None, outside.read, 1)
        outside.note()
        try:
            return await handed
        except Refused:
            return "refused"

    runs = list(run(target, patches))

    assert [[c.function for c in r.calls()] for r in runs] == [
        [outside.read, outside.note]
    ] * 2
    assert [r.return_value for r in runs] == [1, "refused"]
    assert steps == ["thread 1", "loop", "loop"]


def test_what_work_handed_to_a_thread_raises_comes_out_where_it_is_awaited():
    outside = module(read=lambda: "real")
    patch = Patch(outside.read, failures=[Failure(Refused)])

    async def target() -> str:
        handed = asyncio.get_running_loop().run_in_executor(None, outside.read)
        try:
            return await handed
        except Refused:
            return "refused"

    assert [r.return_value for r in run(target, [patch])] == ["real", "refused"]


def test_work_handed_by_a_loop_method_held_on_to_runs_one_at_a_time():
    threads: set[int] = set()
    outside = module(read=lambda: threads.add(threading.get_ident()))

    async def target() -> None:
        hand = asyncio.get_running_loop().run_in_executor
        await asyncio.gather(*(hand(None, outside.read) for _ in range(3)))

    list(run(target, [Patch(outside.read)]))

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

    (result,) = run(target, [Patch(outside.read)])

    assert result.return_value.startswith("chosen")


def test_a_patch_with_no_answer_is_answered_by_what_it_replaced():
    async def real_lines() -> AsyncIterator[str]:
        yield "one"
        yield "two"

    client = Client()
    outside = module(lines=real_lines)
    on_instance = Patch(client.read, failures=[Failure(Refused)])
    on_class = Patch(Client.fetch)
    stream = Patch(outside.lines)

    async def target() -> str:
        try:
            read = client.read()
        except Refused:
            read = "refused"
        lines = [line async for line in outside.lines()]
        return " ".join([read, await Client().fetch(), *lines])

    runs = run(target, [on_instance, on_class, stream])

    assert [r.return_value for r in runs] == [
        "real real one two",
        "refused real one two",
    ]


@pytest.mark.parametrize("times", [2, 3, 50, 100])
def test_a_call_tried_again_is_failed_once_and_then_until_the_code_gives_up(times: int):
    outside = module(read=lambda: "real", log=lambda text: None)
    logged: list[str] = []
    read = Patch(outside.read, fake=lambda: "data", failures=[Failure(Refused)])
    log = Patch(outside.log, fake=logged.append)

    def target() -> str:
        for _ in range(times):
            try:
                return outside.read()
            except Refused:
                outside.log("retrying")
        return "gave up"

    made = list(run(target, [read, log]))

    assert [(str(r), r.return_value) for r in made] == [
        ("no call failing", "data"),
        ("call #0 to outside.read() failing with Refused()", "data"),
        ("call #0 to outside.read() failing with Refused() on every try", "gave up"),
    ]
    assert met(made[2]) == ["Refused()", None] * times
    # The log is answered every time; only the read keeps failing.
    assert logged == ["retrying"] * (1 + times)


def test_code_that_never_gives_up_gets_through_after_a_hundred_tries():
    outside = module(read=lambda: "data")
    read = Patch(outside.read, failures=[Failure(Refused)])

    def target() -> str:
        while True:
            with contextlib.suppress(Refused):
                return outside.read()

    *_, last = run(target, [read])

    assert last.return_value == "data"
    assert met(last) == ["Refused()"] * 100 + [None]
    assert str(last) == (
        "call #0 to outside.read() failing with Refused() on 100 tries, and let"
        " through after them"
    )


def test_each_of_some_things_is_given_up_on_while_the_others_get_through():
    """What they have in common tells the tries of one from those of another."""

    def save(name: str, *, into: str) -> None: ...

    outside = module(save=save)
    patch = Patch(outside.save, failures=[Failure(Refused)])

    def target() -> list[str]:
        saved = []
        for name in ("a", "b"):
            for _ in range(3):
                with contextlib.suppress(Refused):
                    outside.save(name, into="store")
                    saved.append(name)
                    break
        return saved

    assert [(failed_at(r), r.return_value) for r in run(target, [patch])] == [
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
    patch = Patch(outside.send, failures=[Failure(Refused)])

    def target() -> str:
        session = Session()
        for attempt in range(4):
            with contextlib.suppress(Refused):
                outside.send(session, attempt, Odd())
                return "sent"
        return "gave up"

    assert [r.return_value for r in run(target, [patch])] == [
        "sent",
        "sent",
        "gave up",
    ]


def test_a_last_try_made_from_another_line_fails_with_those_before_it():
    """The arguments tell it. Another call to the patch gets through."""
    outside = module(get=lambda url, *, timeout: url)
    patch = Patch(outside.get, failures=[Failure(Refused)])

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

    assert [(failed_at(r), r.return_value) for r in run(target, [patch])] == [
        ([], "page"),
        ([0], "page"),
        ([0, 1, 2], "copy"),
        ([0, 1, 2, 3], "nothing"),
    ]


def test_a_call_with_no_arguments_from_another_line_is_not_another_try():
    """Nothing tells it from a call that has nothing to do with the failure."""
    outside = module(commit=lambda: None)
    patch = Patch(outside.commit, failures=[Failure(Refused)])

    def target() -> str:
        for _ in range(2):
            with contextlib.suppress(Refused):
                outside.commit()
                break
        with contextlib.suppress(Refused):
            outside.commit()
            return "done"
        return "gave up"

    tried = [failed_at(r) for r in run(target, [patch])]

    assert [0, 1] in tried


def test_a_call_a_library_tries_again_is_failed_until_it_gives_up():
    """The lines of a library, here one of Python's, are no path of the code."""
    outside = module(read=lambda nth: "data")
    patch = Patch(outside.read, failures=[Failure(None, label="503")])

    def target() -> object:
        return next(filter(None, map(outside.read, range(3))), "gave up")

    results = [r.return_value for r in run(target, [patch])]

    assert results == ["data", "data", "gave up"]


def test_a_clean_up_that_is_tried_again_is_failed_until_the_code_gives_up():
    outside = module(save=lambda: None, undo=lambda: None)
    patches = [
        Patch(getattr(outside, name), failures=[Failure(Refused)])
        for name in ("save", "undo")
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

    assert [(failed_at(r), r.return_value) for r in run(target, patches)] == [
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
    patch = Patch(outside.lines, failures=[Failure(Refused)])

    async def target() -> object:
        for _ in range(3):
            with contextlib.suppress(Refused):
                return [line async for line in outside.lines()]
        return "gave up"

    given_up = [
        result for result in run(target, [patch]) if result.return_value == "gave up"
    ]

    assert [
        [step_of(call) for call in result.failed_calls()]
        for result in given_up
        if len({step_of(call) for call in result.failed_calls()}) == 1
    ] == [[0, 0, 0], [1, 1, 1], [2, 2, 2]]


def test_a_run_given_as_an_assertion_message_names_its_run():
    outside = module(read=lambda: "real")
    read = Patch(
        outside.read,
        fake=lambda: "ok",
        failures=[Failure("", label="empty")],
    )
    failing = list(run(lambda: outside.read(), [read]))[1]

    with pytest.raises(AssertionError) as caught:
        assert failing.return_value == "ok", failing

    assert str(caught.value).startswith(
        "call #0 to outside.read() failing with empty\n"
    )
