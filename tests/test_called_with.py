"""The target is the function under test, called with what the test gives."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, Result, check, run


class Refused(Exception):
    pass


NO = Refused("no")
REFUSED = Failure(NO)


class Chat:
    """Keeps what is sent, in a message that is sent in pieces."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)

    def note(self, text: str) -> None:
        self.sent.append(text)

    async def answer(self) -> AsyncIterator[str]:
        for part in ("a", "b", "c"):
            yield part


class Message:
    """Counts its pieces, so that it is another one once a run has used it."""

    def __init__(self, chat: Chat) -> None:
        self.chat = chat
        self.pieces = 0

    async def append(self, text: str, *, end: str = "") -> int:
        await self.chat.send(f"{self.pieces}{text}{end}")
        self.pieces += 1
        return self.pieces


def test_the_target_is_called_with_a_list_and_a_dict_every_run():
    api = SimpleNamespace(add=lambda one, two: one + two)

    def add(one: int, *, two: int) -> int:
        return api.add(one, two)

    runs = run(add, [Patch(api.add, failures=[REFUSED])], args=[1], kwargs={"two": 2})

    assert next(runs).return_value == 3
    failed = next(runs)
    assert failed.raised is REFUSED.effect
    first, _ = next(traceback.walk_tb(NO.__traceback__))
    assert first.f_code is add.__code__
    assert failed.return_value is None
    assert list(runs) == []


def test_a_function_makes_the_arguments_anew_for_every_run():
    chat = Chat()

    async def begun() -> list[object]:
        message = Message(chat)
        await message.append("x")
        return [message, "y"]

    runs = run(
        Message.append,
        [Patch(chat.send, failures=[REFUSED])],
        args=begun,
        kwargs={"end": "."},
        reset=[chat],
    )

    happy = next(runs)
    assert happy.return_value == 2
    assert chat.sent == ["0x", "1y."]
    # Only what the target does is the run's, and is failed.
    assert [call.args for call in happy.calls()] == [("1y.",)]
    failed = next(runs)
    assert failed.raised is REFUSED.effect
    assert chat.sent == ["0x"]
    assert list(runs) == []


def test_functions_make_both_kinds_of_arguments_anew_for_every_run():
    chat = Chat()

    async def begun() -> list[object]:
        message = Message(chat)
        await message.append("x")
        return [message, "y"]

    async def ended() -> dict[str, object]:
        await chat.send("end")
        return {"end": "."}

    ends = {"end": "."}
    for args, kwargs, ahead in (
        (begun, ended, ["0x", "end"]),
        (begun, lambda: ends, ["0x"]),
        (begun, lambda: ended(), ["0x", "end"]),
        (lambda: begun(), lambda: ended(), ["0x", "end"]),
        (lambda: [Message(chat), "y"], ended, ["end"]),
        (lambda: [Message(chat), "y"], lambda: ends, []),
    ):
        chat.sent.clear()
        runs = run(
            Message.append,
            [Patch(chat.send, failures=[REFUSED])],
            args=args,
            kwargs=kwargs,
            reset=[chat],
        )
        happy = next(runs)
        assert [*ahead, happy.calls()[0].args[0]] == chat.sent
        assert len(happy.calls()) == 1
        assert next(runs).raised is REFUSED.effect
        assert chat.sent == ahead
        assert list(runs) == []


def test_a_plain_target_takes_what_functions_make_in_turn():
    chat = Chat()

    def note(text: str, *, end: str) -> None:
        chat.note(text + end)

    def first() -> list[object]:
        chat.note("first")
        return ["now"]

    def second() -> dict[str, object]:
        chat.note("second")
        return {"end": "."}

    async def second_later() -> dict[str, object]:
        return second()

    for kwargs in (second, second_later, lambda: second_later()):
        chat.sent.clear()
        runs = run(
            note,
            [Patch(chat.note, failures=[REFUSED])],
            args=first,
            kwargs=kwargs,
            reset=[chat],
        )
        assert len(next(runs).calls()) == 1
        assert chat.sent == ["first", "second", "now."]
        assert next(runs).raised is REFUSED.effect
        assert chat.sent == ["first", "second"]


def test_the_arguments_can_be_made_without_waiting():
    chat = Chat()

    def made() -> list[object]:
        chat.note("ahead")
        return ["now"]

    def note(text: str) -> None:
        chat.note(text)

    runs = run(note, [Patch(chat.note, failures=[REFUSED])], args=made, reset=[chat])
    assert len(next(runs).calls()) == 1
    assert chat.sent == ["ahead", "now"]
    assert next(runs).raised is REFUSED.effect
    assert chat.sent == ["ahead"]


def test_what_answers_a_call_answers_it_as_the_arguments_are_made_too():
    seen: list[str] = []
    api = SimpleNamespace(read=lambda name: pytest.fail("the real one was called"))

    def fake(name: str) -> str:
        seen.append(name)
        return name

    def use(value: str) -> str:
        return value + api.read("late")

    patch = Patch(api.read, fake=fake, failures=[REFUSED])
    runs = run(use, [patch], args=lambda: [api.read("early")])

    assert next(runs).return_value == "earlylate"
    assert next(runs).raised is REFUSED.effect
    assert seen == ["early", "late", "early"]


def test_work_begun_as_the_arguments_are_made_is_failed_once_the_target_goes_on():
    chat = Chat()

    async def begun() -> list[object]:
        async def later() -> None:
            await asyncio.sleep(0)
            await chat.send("later")

        return [asyncio.create_task(later())]

    async def settle(task: asyncio.Task[None]) -> None:
        await task

    runs = run(settle, [Patch(chat.send, failures=[REFUSED])], args=begun, reset=[chat])

    assert next(runs).raised is None
    assert next(runs).raised is REFUSED.effect


@pytest.mark.parametrize("fake", [None, lambda: Chat().answer()])
def test_a_stream_opened_as_the_arguments_are_made_fails_as_the_target_takes_it(fake):
    chat = Chat()

    async def join(parts: AsyncIterator[str]) -> str:
        return "".join([part async for part in parts])

    runs = run(
        join,
        [Patch(chat.answer, fake=fake, failures=[REFUSED])],
        args=lambda: [chat.answer()],
    )

    assert next(runs).return_value == "abc"
    assert [result.raised for result in runs] == [REFUSED.effect] * 4


def test_a_generator_opened_as_the_arguments_are_made_fails_as_the_target_takes_it():
    def lines() -> Iterator[str]:
        yield "a"

    api = SimpleNamespace(lines=lambda: lines())
    runs = run(
        list,
        [Patch(api.lines, failures=[REFUSED])],
        args=lambda: [api.lines()],
    )

    assert next(runs).return_value == ["a"]
    assert [result.raised for result in runs] == [REFUSED.effect] * 2


def test_the_items_of_a_generator_are_what_it_returned():
    api = SimpleNamespace(read=lambda name: name)

    def each(names: str) -> Iterator[str]:
        for name in names:
            yield api.read(name)

    async def each_async(names: str) -> AsyncIterator[str]:
        for name in names:
            yield api.read(name)

    for target in (each, each_async):
        for args in (["ab"], lambda: ["ab"]):
            runs = run(target, [Patch(api.read, failures=[REFUSED])], args=args)
            assert next(runs).return_value == ["a", "b"]
            # Those that came before it raised are told as well.
            left = []
            for result in runs:
                assert result.raised is REFUSED.effect
                left.append(result.return_value)
            assert left[:2] == [[], ["a"]]


def test_what_is_raised_with_nothing_failing_comes_out():
    api = SimpleNamespace(read=lambda: None)

    def broken() -> None:
        api.read()
        raise Refused

    with pytest.raises(Refused):
        next(run(broken, [Patch(api.read, failures=[REFUSED])]))


def test_what_is_raised_and_not_looked_at_ends_the_test():
    api = SimpleNamespace(read=lambda: None)

    def read() -> None:
        api.read()

    def runs() -> Iterator[Result[None]]:
        return run(read, [Patch(api.read, failures=[REFUSED])])

    def nothing_is_returned(result: Result[None]) -> None:
        assert result.return_value is None

    def a_failure_is_raised(result: Result[None]) -> None:
        if result.failures():
            assert result.raised is REFUSED.effect

    with pytest.raises(Refused) as escaped:
        check(runs(), nothing_is_returned)
    assert escaped.value.__notes__[-1] == (
        "footfault: where raising this is right, say so with `result.raised`"
    )
    with pytest.raises(Refused):
        list(runs())
    assert check(runs(), nothing_is_returned, a_failure_is_raised) == 2


def test_a_run_tells_what_the_target_raised():
    api = SimpleNamespace(read=lambda: None)

    def read() -> None:
        api.read()

    def it_returns(result: Result[None]) -> None:
        assert result.raised is None

    runs = run(read, [Patch(api.read, failures=[REFUSED])])
    next(runs)
    assert next(runs).explain().endswith("the target raised Refused('no')")
    with pytest.raises(AssertionError, match=r"the target raised Refused\('no'\)"):
        check(run(read, [Patch(api.read, failures=[REFUSED])]), it_returns)


@pytest.mark.parametrize("args", ["ab", 3, {"a": 1}])
def test_arguments_that_are_no_list_are_refused_before_anything_runs(args):
    with pytest.raises(TypeError, match="`args` takes a list of what to call"):
        run(print, [], args=args)


@pytest.mark.parametrize("wait", [False, True])
def test_a_function_that_gives_no_list_is_refused_with_the_run_named(wait: bool):
    api = SimpleNamespace(read=lambda: None)

    async def given_later() -> str:
        return "ab"

    with pytest.raises(TypeError, match="`args` takes a list") as refused:
        next(run(print, [Patch(api.read)], args=given_later if wait else lambda: "ab"))
    assert refused.value.__notes__ == [
        "footfault: in `args`, ahead of the run with no call failing"
    ]


@pytest.mark.parametrize("kwargs", ["ab", 3, [("a", 1)]])
def test_keyword_arguments_that_are_no_dict_are_refused_before_anything_runs(kwargs):
    with pytest.raises(TypeError, match="`kwargs` takes a dict of what to call"):
        run(print, [], kwargs=kwargs)


@pytest.mark.parametrize("wait", [False, True])
def test_a_function_that_gives_no_dict_is_refused_with_the_run_named(wait: bool):
    api = SimpleNamespace(read=lambda: None)

    async def given_later() -> list[str]:
        return ["ab"]

    kwargs = given_later if wait else lambda: ["ab"]
    for args in ((), list):
        with pytest.raises(TypeError, match="`kwargs` takes a dict") as refused:
            next(run(print, [Patch(api.read)], args=args, kwargs=kwargs))
        assert refused.value.__notes__ == [
            "footfault: in `kwargs`, ahead of the run with no call failing"
        ]


def test_a_coroutine_given_by_a_plain_function_is_awaited_for_the_arguments():
    api = SimpleNamespace(read=lambda name: name)

    async def given() -> list[str]:
        return ["a"]

    def read(name: str) -> str:
        return api.read(name)

    runs = run(read, [Patch(api.read, failures=[REFUSED])], args=lambda: given())

    assert next(runs).return_value == "a"
