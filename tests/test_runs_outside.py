"""The parts of `_runs` that run what a test gives them, each on its own with that
failing."""

from __future__ import annotations

import asyncio
import inspect
import sys
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from types import TracebackType, coroutine

import pytest

from footfault import Call, Failure, Patch, Result, run
from footfault._callers_logic import _says
from footfault._plans_logic import _equal
from footfault._runs import (
    _all_items,
    _answering,
    _awaited,
    _awaiting,
    _call_on_a_loop,
    _call_target,
    _calling,
    _Either,
    _Entered,
    _EnteredAsync,
    _failed,
    _iterating,
    _new,
    _Plan,
    _read_as,
    _resolved,
    _run,
    _stand_in,
    _Start,
    _streaming,
    _take_turns,
    _taken_from,
    _takes,
    _Target,
    _ways,
)
from footfault._telling_logic import (
    _Brief,
)

LOST = Failure(OSError("lost"))


class Service:
    """What the code under test calls, and what a test gives to be called."""

    def ask(self, *_: object) -> object:
        return "answer"

    async def ask_later(self, *_: object) -> object:
        return "answer"

    def send(self) -> object:
        return "sent"

    def args(self) -> object:
        return [1]

    def kwargs(self) -> object:
        return {"by": 2}

    def target(self, *given: object, **named: object) -> object:
        return given, named

    async def args_later(self) -> object:
        return [1]

    async def kwargs_later(self) -> object:
        return {"by": 2}

    async def target_later(self, *given: object, **named: object) -> object:
        return given, named

    def begin(self) -> None: ...

    def clear(self) -> object: ...


class Strict(Exception):
    def __init__(self) -> None:
        super().__init__("made")


def test_an_exception_that_takes_arguments_is_told_to_be_given_itself():
    needs = Failure(TypeError("missing 1 required positional argument: 'code'"))
    odd = Failure(ValueError("odd"))
    patches = [Patch(Strict.__init__, failures=[needs, odd])]
    for result in run(_new, patches, args=[Strict]):
        if not result.failures():
            assert type(result.return_value) is Strict
            continue
        assert [result.raised] == [each.effect for each in result.failures()]
        notes = "\n".join(getattr(result.raised, "__notes__", []))
        assert ("Give the exception itself: `Failure(Strict(...))`" in notes) == (
            needs in result.failures()
        )


class Array:
    def __init__(self, *items: int) -> None:
        self.items = items

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Array) and self.items == other.items

    __hash__ = None


def test_what_cannot_be_compared_or_gives_no_bool_is_not_equal():
    failures = [
        Failure(ValueError("the shapes differ")),
        Failure([True, True], label="one for each item"),
    ]
    patches = [Patch(Array.__eq__, failures=failures)]
    for result in run(_equal, patches, args=[Array(1, 2), Array(1, 2)]):
        assert result.raised is None
        assert result.return_value is (not result.failures())


def tools() -> list[str | None]:
    """Who has each place of `sys.monitoring`."""
    return [sys.monitoring.get_tool(each) for each in range(6)]


@pytest.mark.parametrize("planned", [False, True])
def test_a_run_puts_everything_back_however_what_it_was_given_fails(planned: bool):
    service = Service()

    def sending() -> object:
        try:
            sent = service.send()
        except TimeoutError:
            sent = "timed out"
        return sent, service.ask()

    async def never_run() -> None: ...

    # The run this drives fails `send`, and the test fails the rest.
    timed_out = Failure(TimeoutError("timed out"))
    sends = Patch(service.send, failures=[timed_out])
    happy = Result[object](_calls=[Call(sends, (), {}, _ways=[timed_out])])
    plan = _Plan(happy, 0, [_Start(0, timed_out)]) if planned else None
    asleep = Failure(never_run, label="a coroutine")
    exits = Failure(SystemExit(3))
    patches = [
        Patch(service.clear, failures=[LOST, asleep]),
        Patch(service.ask, failures=[LOST, exits]),
    ]

    def given() -> list[object]:
        made = Result[object](0 if planned else None)
        made._starts = [] if plan is None else plan.starts
        target = _Target(sending, (), {})
        return [target, [sends], [service.clear], made, plan, []]

    before = tools()
    for result in run(_run, patches, args=given):
        assert tools() == before
        assert vars(service) == {}
        if result.failed_calls(to=service.clear):
            assert result.calls(to=service.ask) == []
            assert "in `reset`" in "\n".join(getattr(result.raised, "__notes__", []))
            assert isinstance(
                result.raised, TypeError if asleep in result.failures() else OSError
            )
            continue
        failed = [each.effect for each in result.failures()]
        if failed and not planned:
            assert [result.raised] == failed
            notes = "\n".join(getattr(result.raised, "__notes__", []))
            assert "no call failing" in notes
            continue
        # What the target raises after a failure is for the test to look at.
        assert result.raised is None
        ended = result.return_value
        assert [ended.raised] == (failed or [None])
        assert ended.failures() == [timed_out] * planned
        if not failed:
            sent = "timed out" if planned else "sent"
            assert ended.return_value == (sent, "answer")


NO_LIST = Failure("ab", label="no list")
NO_DICT = Failure("ab", label="no dict")


def test_the_target_is_called_once_what_it_takes_is_made():
    service = Service()
    inner = Result[object]()
    # In the order they are to be called, with what is being made then.
    preparing: dict[object, str] = {
        service.args: "args",
        service.kwargs: "kwargs",
        service.begin: "",
        service.target: "",
    }
    patches = [
        Patch(service.args, failures=[LOST, NO_LIST]),
        Patch(service.kwargs, failures=[LOST, NO_DICT]),
        Patch(service.begin, failures=[LOST]),
        Patch(service.target, failures=[LOST]),
    ]

    def given() -> list[object]:
        target = _Target(service.target, service.args, service.kwargs)
        return [target, inner, service.begin]

    for result in run(_call_target, patches, args=given, reset=[inner]):
        called = [call.function for call in result.calls()]
        assert called == list(preparing)[: len(called)]
        assert inner._preparing == preparing[called[-1]]
        if not result.failures():
            assert result.return_value == ((1,), {"by": 2})
            continue
        # Nothing is called after what failed.
        assert result.calls()[-1].failure is not None
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert isinstance(result.raised, TypeError)
            assert f"`{inner._preparing}` takes a" in str(result.raised)


def test_the_target_is_called_on_a_loop_once_what_it_takes_is_made():
    service = Service()
    inner = Result[object]()
    began: list[str] = []
    preparing: dict[object, str] = {
        service.args_later: "args",
        service.kwargs_later: "kwargs",
        service.target_later: "",
    }
    patches = [
        Patch(service.args_later, failures=[LOST, NO_LIST]),
        Patch(service.kwargs_later, failures=[LOST, NO_DICT]),
        Patch(service.target_later, failures=[LOST]),
    ]

    def given() -> list[object]:
        makers = service.args_later, service.kwargs_later
        target = _Target(service.target_later, *makers)
        return [target, *makers, inner, lambda: began.append("began")]

    for result in run(_call_on_a_loop, patches, args=given, reset=[inner, began]):
        called = [call.function for call in result.calls()]
        assert called == list(preparing)[: len(called)]
        assert inner._preparing == preparing[called[-1]]
        assert began == ["began"] * (service.target_later in called)
        if not result.failures():
            assert result.return_value == ((1,), {"by": 2})
            continue
        assert result.calls()[-1].failure is not None
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert isinstance(result.raised, TypeError)
            assert f"`{inner._preparing}` takes a" in str(result.raised)


class Pages:
    async def turned(self) -> AsyncGenerator[int]:
        for page in range(3):
            yield page


def test_the_items_that_came_before_a_stream_failed_are_kept():
    pages = Pages()
    inner = Result[object]()
    cut_short = Failure(StopAsyncIteration)
    patches = [Patch(pages.turned, failures=[LOST, cut_short])]
    for result in run(
        _all_items, patches, args=lambda: [pages.turned(), inner], reset=[inner]
    ):
        if result.failures():
            # Each step gives an item, and the last finds that it has ended.
            came = list(range(3))[: len(result.calls()) - 1]
        else:
            came = [0, 1, 2]
        assert inner.return_value == came
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == came


class Loop(asyncio.SelectorEventLoop):
    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)


def test_work_for_a_thread_ends_as_it_is_handed_whatever_loop_it_is():
    loops: list[Loop] = []

    def given() -> list[Loop]:
        loops.append(Loop())
        return loops[-1:]

    def is_first(_: Loop, name: str, value: object) -> bool:
        return name == "run_in_executor"

    # A loop written in C lets none of its methods be replaced, so the first it is
    # asked for is refused.
    refuses = Failure(AttributeError("read-only"), when=is_first)
    patches = [Patch(Loop.__setattr__, failures=[refuses])]
    for result in run(_take_turns, patches, args=given):
        assert result.raised is None
        done: list[int] = []
        for nth in range(3):
            loops[-1].run_in_executor(None, done.append, nth)
            assert done == list(range(nth + 1))
        loops[-1].close()


class Shown:
    def __repr__(self) -> str:
        return "<Shown whole>"


def test_what_cannot_show_itself_is_shown_by_its_class_and_never_at_length():
    failures = [
        Failure(ValueError("not made yet")),
        Failure("a" * 500, label="long"),
        Failure("<Shown at 0x7f00aa>", label="with its address"),
    ]
    patches = [Patch(Shown.__repr__, failures=failures)]
    for result in run(_Brief.repr_instance, patches, args=[_Brief(40), Shown(), 1]):
        assert result.raised is None
        said = result.return_value
        assert len(said) <= 40
        assert "0x" not in said
        if not result.failures():
            assert said == "<Shown whole>"
        elif failures[1] not in result.failures():
            assert "Shown" in said


class Asking:
    """Calls of every kind that ask a service, and tell when they are over."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self.over = 0

    def plain(self, name: str) -> object:
        try:
            return name, self.service.ask()
        finally:
            self.over += 1

    async def later(self, name: str) -> object:
        return self.plain(name)

    def each(self, name: str) -> Generator[object]:
        yield "first"
        yield self.plain(name)

    async def each_later(self, name: str) -> AsyncGenerator[object]:
        yield "first"
        yield self.plain(name)


@pytest.mark.parametrize("by_fake", [False, True])
@pytest.mark.parametrize("kind", ["plain", "later", "each", "each_later"])
def test_a_stand_in_gives_what_its_answer_gives_or_raises(kind: str, by_fake: bool):
    service = Service()
    asking = Asking(service)
    answer = getattr(asking, kind)
    replaced = getattr(Asking(service), kind) if by_fake else answer
    inner = Result[object]()
    patch = Patch(replaced, fake=answer if by_fake else None)
    stand_in = _stand_in(patch, replaced, inner)
    # What a fake raises as it runs is no sign that it takes other arguments.
    broken = Failure(TypeError("unsupported operand"))
    patches = [Patch(service.ask, failures=[LOST, broken])]
    for result in run(stand_in, patches, args=["a"], reset=[inner, asking]):
        assert asking.over == 1
        assert inner._mistakes == []
        # Each step of a stream is a call: the two items, and the end.
        steps = 1 if kind in ("plain", "later") else 2 if result.failures() else 3
        assert [call.args for call in inner.calls()] == [("a",)] * steps
        assert inner.failures() == []
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
        else:
            given = ("a", "answer")
            assert result.return_value == (given if steps == 1 else ["first", given])


@pytest.mark.parametrize("by_fake", [False, True])
def test_what_answers_is_the_fake_or_the_original_without_what_it_is_bound_to(
    by_fake: bool,
):
    service = Service()
    asking = Asking(service)
    inner = Result[object]()

    def fake(owner: object, name: str) -> object:
        assert owner is asking
        return asking.plain(name)

    answer = _answering(
        Patch(asking.plain, fake=fake if by_fake else None), asking.plain, inner, 1
    )
    broken = Failure(TypeError("unsupported operand"))
    patches = [Patch(service.ask, failures=[LOST, broken])]
    for result in run(answer, patches, args=[asking, "a"]):
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
        else:
            assert result.return_value == ("a", "answer")
        assert inner._mistakes == []

    # Only a fake that does not take what the call is given is a mistake.
    with pytest.raises(TypeError) as misfit:
        answer(asking)
    assert inner._mistakes == ([misfit.value] if by_fake else [])
    assert hasattr(misfit.value, "__notes__") is by_fake


@pytest.mark.parametrize(
    ("kind", "builds"),
    [
        ("plain", lambda patch, *rest: _calling(patch, Service.ask, *rest)),
        ("each", lambda patch, *rest: _calling(patch, Service.ask, *rest)),
        ("each_later", lambda patch, *rest: _calling(patch, Service.ask, *rest)),
        ("later", _awaiting),
        ("each", _iterating),
        ("each_later", _streaming),
    ],
)
def test_each_kind_of_stand_in_records_its_arguments_and_gives_what_is_answered(
    kind: str, builds: Callable[..., Callable[..., object]]
):
    service = Service()
    asking = Asking(service)
    answer = getattr(asking, kind)
    inner = Result[object]()
    stand_in = builds(Patch(answer), inner, lambda _, name: answer(name), ("bound",), 1)
    patches = [Patch(service.ask, failures=[LOST])]
    for result in run(stand_in, patches, args=["skipped", "a"], reset=[inner, asking]):
        assert asking.over == 1
        steps = 1 if kind in ("plain", "later") else 2 if result.failures() else 3
        assert [call.args for call in inner.calls()] == [("bound", "a")] * steps
        if result.failures():
            assert result.raised is LOST.effect
        else:
            given = ("a", "answer")
            assert result.return_value == (given if steps == 1 else ["first", given])


@pytest.mark.parametrize("kind", ["each", "each_later"])
def test_a_stream_that_was_given_is_gone_through_step_by_step(kind: str):
    service = Service()
    asking = Asking(service)
    inner = Result[object]()
    patch = Patch(getattr(asking, kind))

    def go_on(name: str) -> object:
        return _taken_from(patch, inner, getattr(asking, kind)(name))(name)

    patches = [Patch(service.ask, failures=[LOST])]
    for result in run(go_on, patches, args=["a"], reset=[inner, asking]):
        assert asking.over == 1
        assert len(inner.calls()) == (2 if result.failures() else 3)
        if result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == ["first", ("a", "answer")]


def test_a_failure_that_is_a_function_gives_what_it_gives_or_raises():
    service = Service()
    nothing = Failure(None, label="nothing")
    patches = [Patch(service.ask, failures=[LOST, nothing])]
    for result in run(
        _failed, patches, args=lambda: [Failure(service.ask), ("a",), {}]
    ):
        assert [call.args for call in result.calls()] == [("a",)]
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == (None if result.failures() else "answer")


def test_a_call_that_cannot_say_what_it_takes_is_taken_to_take_it():
    failures = [
        Failure(ValueError("no signature found for builtin")),
        Failure(TypeError("not supported by signature")),
    ]
    patches = [Patch(inspect.signature, failures=failures)]
    for result in run(_takes, patches, args=[Service().begin, ("one too many",), {}]):
        assert result.raised is None
        assert result.return_value is bool(result.failures())


def test_a_call_that_cannot_be_asked_of_its_kind_is_not_of_it():
    service = Service()
    failures = [Failure(AttributeError("_is_coroutine")), Failure(KeyError("_is"))]
    patches = [Patch(service.ask, fake=lambda _: True, failures=failures)]
    for result in run(_says, patches, args=lambda: [service.ask, len]):
        assert result.raised is None
        assert result.return_value is (not result.failures())


class Remote:
    """A call that makes up its name as it is asked for it."""

    def __getattr__(self, name: str) -> object:
        return {"__name__": "remote", "__qualname__": "Api.remote"}[name]

    def __call__(self) -> None: ...


def test_a_stand_in_keeps_its_own_name_where_the_call_cannot_give_one():
    made: list[Callable[[], None]] = []

    def given() -> list[object]:
        def own() -> None: ...

        own.__qualname__ = "own"
        made.append(own)
        return [own, Remote(), Service.ask]

    failures = [
        Failure(AttributeError("not there")),
        Failure(KeyError("not there")),
        Failure(5, label="no name"),
    ]
    patches = [Patch(Remote.__getattr__, failures=failures)]
    for result in run(_read_as, patches, args=given):
        assert result.raised is None
        failed = {call.args[1] for call in result.failed_calls()}
        for name, theirs in {
            "__name__": "remote",
            "__qualname__": "Api.remote",
        }.items():
            assert getattr(made[-1], name) == ("own" if name in failed else theirs)
        assert inspect.unwrap(made[-1]) is Service.ask


def test_a_when_that_raises_is_kept_as_a_mistake_of_the_test():
    service = Service()
    inner = Result[object]()
    always = Failure(OSError)
    does_not_hold = Failure(False, label="does not hold")
    patches = [Patch(service.ask, failures=[LOST, does_not_hold])]
    asked: list[Failure] = []

    def given() -> list[object]:
        asked[:] = [Failure(OSError, when=service.ask), always]
        return [inner, Patch(len, failures=list(asked)), ("a",), {}]

    for result in run(_ways, patches, args=given, reset=[inner]):
        assert [call.args for call in result.calls()] == [("a",)]
        if LOST in result.failures():
            assert result.raised is LOST.effect
            assert inner._mistakes == [result.raised]
            notes = "\n".join(getattr(result.raised, "__notes__", []))
            assert "raised by the `when` of a failure of builtins.len" in notes
            continue
        assert inner._mistakes == []
        assert result.return_value == ([always] if result.failures() else asked)


@pytest.mark.parametrize("name", ["ask", "ask_later"])
def test_what_fails_later_gives_what_it_does_then(name: str):
    service = Service()
    act = getattr(service, name)
    patches = [Patch(act, failures=[LOST])]
    for result in run(_awaited, patches, args=lambda: [getattr(service, name)]):
        if result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == "answer"


def test_what_can_be_awaited_gives_what_awaiting_it_does():
    service = Service()
    patches = [Patch(service.ask_later, failures=[LOST])]
    for result in run(_resolved, patches, args=lambda: [service.ask_later()]):
        if result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == "answer"


class Room:
    """Something to enter, which counts who is in."""

    def __init__(self) -> None:
        self.within = 0

    def __enter__(self) -> str:
        self.within += 1
        return "in"

    def __exit__(
        self,
        kind: type[BaseException] | None,
        raised: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        self.within -= 1
        return False

    async def __aenter__(self) -> str:
        return self.__enter__()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        raised: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        return self.__exit__(kind, raised, traceback)


@pytest.mark.parametrize(
    ("enter", "kind", "of_the_room"),
    [
        (_Entered.__enter__, _Entered, Room.__enter__),
        (_EnteredAsync.__aenter__, _EnteredAsync, Room.__aenter__),
    ],
)
def test_what_a_failure_gives_to_enter_is_entered_in_its_place(
    enter: Callable[..., object],
    kind: type[_Entered | _EnteredAsync],
    of_the_room: Callable[..., object],
):
    service = Service()
    room = Room()
    nothing = Failure(None, label="nothing to enter")
    patches = [
        Patch(service.ask, fake=lambda: room, failures=[LOST, nothing]),
        Patch(of_the_room, failures=[LOST]),
    ]
    for result in run(enter, patches, args=lambda: [kind(service.ask)], reset=[room]):
        assert room.within == (not result.failures())
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == (None if result.failures() else "in")


def entered(room: Room, raised: BaseException) -> list[object]:
    entering = _Entered(lambda: room)
    entering.__enter__()
    return [entering, type(raised), raised, None]


async def entered_async(room: Room, raised: BaseException) -> list[object]:
    entering = _EnteredAsync(lambda: room)
    await entering.__aenter__()
    return [entering, type(raised), raised, None]


@pytest.mark.parametrize(
    ("leave", "entering", "of_the_room"),
    [
        (_Entered.__exit__, entered, Room.__exit__),
        (_EnteredAsync.__aexit__, entered_async, Room.__aexit__),
    ],
)
def test_what_was_entered_in_its_place_is_told_what_was_raised_and_has_its_say(
    leave: Callable[..., object],
    entering: Callable[[Room, BaseException], object],
    of_the_room: Callable[..., object],
):
    room = Room()
    raised = KeyError("within")
    swallows = Failure(True, label="swallows it")
    patches = [Patch(of_the_room, failures=[LOST, swallows])]
    for result in run(
        leave, patches, args=lambda: entering(room, raised), reset=[room]
    ):
        assert [call.args[2] for call in result.calls()] == [raised]
        if LOST in result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value is bool(result.failures())


@coroutine
def pausing() -> Generator[str, object, object]:
    return (yield "paused")


async def asking(service: Service) -> object:
    """Asks as it starts, and again if it is interrupted."""
    try:
        service.ask("start")
        return await pausing()
    except KeyError:
        service.ask("interrupted")
        return await pausing()


def awaited(service: Service) -> _Either:
    return _Either(lambda: None, asking(service))


def interrupted(service: Service) -> list[object]:
    either = awaited(service)
    either.send(None)
    return [either, KeyError]


@pytest.mark.parametrize(
    ("step", "given", "asked"),
    [
        (_Either.send, lambda service: [awaited(service), None], "start"),
        (_Either.throw, interrupted, "interrupted"),
    ],
)
def test_a_step_of_what_is_awaited_gives_what_that_gives_or_raises(
    step: Callable[..., object],
    given: Callable[[Service], Sequence[object]],
    asked: str,
):
    service = Service()
    patches = [Patch(service.ask, failures=[LOST])]
    for result in run(step, patches, args=lambda: given(service)):
        assert [call.args for call in result.calls()] == [(asked,)]
        if result.failures():
            assert result.raised is LOST.effect
        else:
            assert result.return_value == "paused"
