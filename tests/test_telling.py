"""What a run, an error, and a traceback tell whoever writes the test."""

from __future__ import annotations

import contextlib
import re
import traceback
from collections.abc import Callable, Sequence
from functools import partialmethod
from types import SimpleNamespace
from typing import cast

import pytest

from footfault import Call, Failure, Patch, Result, run


def step_of(call: Call) -> int | None:
    """Which step of a stream a call is, as its text says."""
    said = re.search(r" step (\d+)$", str(call))
    return None if said is None else int(said[1])


class Refused(Exception):
    pass


class Awaited:
    """A call that is an object, awaited like a function."""

    async def __call__(self) -> str:
        return "real"


def test_a_run_gives_the_calls_to_a_patch_that_failed():
    store = SimpleNamespace(put=lambda name: None, drop=lambda name: None)
    mirror = SimpleNamespace(put=lambda name: None)
    to_store, to_mirror, drop = patches = [
        Patch(getattr(owner, name), failures=[Failure(OSError)])
        for owner, name in ((store, "put"), (mirror, "put"), (store, "drop"))
    ]

    def target() -> None:
        for put in (lambda: store.put("a"), lambda: mirror.put("b")):
            try:
                put()
            except OSError:
                with contextlib.suppress(OSError):
                    store.drop("a")

    def names(calls: list[Call]) -> list[object]:
        return [call.args[0] for call in calls]

    seen = [
        [
            names(result.failed_calls(to=which))
            for which in (to_store, store.put, to_mirror, mirror.put, drop, store.drop)
        ]
        for result in run(target, patches)
    ]

    assert seen == [
        [[], [], [], [], [], []],
        [["a"], ["a"], [], [], [], []],
        [[], [], ["b"], ["b"], [], []],
        [["a"], ["a"], [], [], ["a"], ["a"]],
        [[], [], ["b"], ["b"], ["a"], ["a"]],
    ]


def test_a_run_gives_every_call_to_a_patch():
    store = SimpleNamespace(put=lambda name: None, drop=lambda name: None)
    mirror = SimpleNamespace(put=lambda name: None)
    to_store, to_mirror, drop = patches = [
        Patch(
            getattr(owner, name),
            failures=[Failure(OSError)] if owner is store else [],
        )
        for owner, name in ((store, "put"), (mirror, "put"), (store, "drop"))
    ]

    def target() -> None:
        for name in ("a", "b"):
            try:
                store.put(name)
            except OSError:
                with contextlib.suppress(OSError):
                    store.put(name)
            mirror.put(name.upper())

    def names(calls: list[Call]) -> list[object]:
        return [call.args[0] for call in calls]

    seen = [
        [
            names(result.calls(to=which))
            for which in (to_store, store.put, to_mirror, mirror.put, drop, store.drop)
        ]
        for result in run(target, patches)
    ]

    assert seen == [
        [["a", "b"], ["a", "b"], ["A", "B"], ["A", "B"], [], []],
        [["a", "a", "b"], ["a", "a", "b"], ["A", "B"], ["A", "B"], [], []],
        [["a", "b", "b"], ["a", "b", "b"], ["A", "B"], ["A", "B"], [], []],
        [["a", "a", "b"], ["a", "a", "b"], ["A", "B"], ["A", "B"], [], []],
        [["a", "a", "b", "b"], ["a", "a", "b", "b"], ["A", "B"], ["A", "B"], [], []],
        [["a", "b", "b"], ["a", "b", "b"], ["A", "B"], ["A", "B"], [], []],
    ]


def test_a_run_gives_how_its_calls_failed_and_how_those_to_a_patch_did():
    store = SimpleNamespace(put=lambda: None, drop=lambda: None)
    full, gone = Failure(OSError), Failure(OSError)
    patches = [
        Patch(store.put, failures=[full, gone]),
        Patch(store.drop, failures=[gone]),
    ]

    def target() -> None:
        try:
            store.put()
        except OSError:
            with contextlib.suppress(OSError):
                store.drop()

    seen = [
        (
            result.failures(),
            result.failures(to=store.put),
            result.failures(to=store.drop),
        )
        for result in run(target, patches)
    ]

    assert seen[0] == ([], [], [])
    assert ([full], [full], []) in seen
    assert ([gone], [gone], []) in seen
    assert ([full, gone], [full], [gone]) in seen


def test_the_calls_to_a_method_are_asked_for_as_the_code_gets_to_it():
    class Api:
        def send(self, how: str = "") -> str:
            return how

        fast = partialmethod(send, "fast")

        @staticmethod
        def ping() -> str:
            return "pong"

        @classmethod
        def make(cls) -> str:
            return "made"

    api = Api()
    calls = [lambda: api.send, lambda: api.fast, lambda: api.ping, lambda: api.make]
    for asked in calls:
        (result,) = run(lambda asked=asked: asked()(), [Patch(asked())])

        assert result.calls(to=asked()) == result.calls()
        assert len(result.calls()) == 1
    (result,) = run(lambda: api.send(), [Patch(Api.send)])
    assert result.calls(to=Api.send) == result.calls()
    # That of one instance is not that of the class.
    with pytest.raises(ValueError, match="Those given are"):
        result.calls(to=api.send)


def test_each_step_of_a_stream_is_a_call_to_its_patch():
    api = SimpleNamespace(lines=lambda: iter(["x", "y"]), close=lambda: None)

    def target() -> list[str]:
        got = list(api.lines())
        api.close()
        return got

    stream = Patch(api.lines, fake=lambda: (line for line in ("x", "y")))
    (result,) = run(target, [stream, Patch(api.close)])

    steps = result.calls(to=api.lines)
    assert result.return_value == ["x", "y"]
    assert steps == [
        call for call in result.calls() if call.function is stream.function
    ]
    assert [step_of(call) for call in steps] == list(range(len(steps)))
    assert len(steps) > 1


@pytest.mark.parametrize("ask", [Result.calls, Result.failed_calls, Result.failures])
def test_asking_for_a_patch_that_is_not_given_is_refused(
    ask: Callable[..., Sequence[object]],
):
    outside = SimpleNamespace(read=lambda: "real", close=lambda: None)
    given = [Patch(outside.read), Patch(outside.close)]
    (result,) = run(lambda: outside.read(), given)

    # One that is given and was not called, or did not fail, is no mistake.
    assert ask(result, to=outside.close) == []
    with pytest.raises(
        ValueError,
        match=r"No patch given to `run` is <function .*\. Those given are",
    ):
        ask(result, to=lambda: "real")
    with pytest.raises(
        ValueError, match=r"No patch given to `run` is SimpleNamespace.r"
    ):
        ask(result, to=Patch(outside.read))


class Sender:
    def send(self, text: str) -> str:
        return text


ANSWERS: dict[str, Callable[..., object]] = {
    "function": lambda text: text,
    "coroutine": Awaited(),
    "written in C": len,
}


def swallowed() -> str:
    try:
        return Sender().send("a") + Sender().send("b")
    except (TypeError, Refused):
        return "failed"


def turned_into_another() -> str:
    try:
        return Sender().send("a")
    except TypeError as error:
        raise RuntimeError from error


def let_through() -> str:
    return Sender().send("a")


@pytest.mark.parametrize("target", [swallowed, turned_into_another, let_through])
@pytest.mark.parametrize("answer", ANSWERS)
def test_an_answer_that_does_not_take_the_arguments_stops_the_runs(
    answer: str, target: Callable[[], str]
):
    patch = Patch(Sender.send, fake=ANSWERS[answer], failures=[Failure(Refused)])

    with pytest.raises(TypeError, match="argument") as caught:
        next(run(target, [patch]))

    assert caught.value.__notes__ == [
        (
            "footfault: the fake of Sender.send does not take the arguments the"
            " call was made with. For a method of a class, they start with the"
            " instance, or with the class for a class method."
        ),
        "footfault: no call failing",
    ]


def test_an_answer_that_raises_of_itself_is_left_to_the_code():
    def refuse(_: Sender, text: str) -> str:
        raise TypeError(text)

    unbound = cast("Callable[..., str]", Sender.send)

    for answer in (refuse, lambda *_: unbound("a")):
        patch = Patch(Sender.send, fake=answer)
        assert [result.return_value for result in run(swallowed, [patch])] == ["failed"]


def test_an_answer_an_instance_holds_is_not_told_of_the_class():
    sender = Sender()
    patch = Patch(sender.send, fake=lambda: "a")

    with pytest.raises(TypeError) as caught:
        next(run(lambda: sender.send("a"), [patch]))

    assert caught.value.__notes__[0].endswith("the call was made with.")


async def lost_later() -> str:
    return "lost"


@pytest.mark.parametrize(
    ("failure", "label"),
    [
        (Failure(TimeoutError), "TimeoutError()"),
        (Failure(OSError("cut")), "OSError('cut')"),
        (Failure(OSError, label="cut"), "cut"),
        (Failure({"ok": False}), "{'ok': False}"),
        # An address differs from one run of the tests to the next.
        (Failure(SimpleNamespace()), "namespace()"),
        (Failure(object()), "<object>"),
        (Failure(None), "None"),
        (Failure(object(), label="lost"), "lost"),
        (Failure(print), "print"),
        (Failure(lost_later), "lost_later"),
        (Failure(print, label="shown"), "shown"),
    ],
)
def test_a_failure_with_no_label_is_named_by_what_it_is_made_from(
    failure: Failure, label: str
):
    assert str(failure) == label


@pytest.mark.parametrize("given", [{"ok": False}, None, "", [1]])
def test_a_value_is_returned_as_it_is(given: object):
    api = SimpleNamespace(read=lambda: "real")
    patch = Patch(api.read, failures=[Failure(given)])

    _, failed = run(lambda: api.read(), [patch])

    assert failed.return_value is given


def test_an_exception_given_once_is_raised_in_each_run_as_it_was_given():
    api = SimpleNamespace(read=lambda: "real")
    cut = OSError("cut")
    cut.add_note("given")
    cut.__cause__ = cause = ValueError()
    told: list[tuple[object, ...]] = []

    def target() -> None:
        for _ in range(3):
            try:
                try:
                    raise KeyError
                except KeyError:
                    api.read()
            except OSError as error:
                frames = traceback.extract_tb(error.__traceback__)
                told.append((error, tuple(error.__notes__), len(frames)))
                assert isinstance(error.__context__, KeyError | None)
                assert error.__cause__ is cause
                error.add_note("added by the code")

    list(run(target, [Patch(api.read, failures=[Failure(cut)])]))

    assert len(told) > 3
    assert set(told) == {(cut, ("given",), told[0][2])}
