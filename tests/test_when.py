"""Failures of only the calls their `when` holds for."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from types import SimpleNamespace

import pytest

from footfault import Failure, InconsistentCallsError, NoCallToFailError, Patch, run


class Refused(Exception):
    pass


def nothing(name: str) -> str:
    return f"did {name}"


def once(start: Callable[[str], object]) -> object:
    return [start("git"), start("rsync"), start("git")]


def retried(start: Callable[[str], object]) -> object:
    done: list[object] = []
    for name in ("git", "rsync", "rsync"):
        for _ in range(3):
            try:
                done.append(start(name))
            except Refused:
                done.append(f"{name} refused")
            else:
                break
    return done


def undone(start: Callable[[str], object]) -> object:
    try:
        return [start("rsync"), start("git"), start("rsync")]
    except Refused:
        try:
            return [start("git"), start("git"), start("rsync")]
        except Refused:
            return "not undone"


@pytest.mark.parametrize("program", [once, retried, undone])
def test_programs_run_by_one_function_fail_as_functions_of_their_own_would(
    program: Callable[[Callable[[str], object]], object],
):
    """One function that runs two programs, whose failures say which program
    they are of, against a function for each."""

    def failures(name: str, *, told: bool) -> list[Failure]:
        def when(given: str) -> bool:
            return given == name

        only = when if told else None
        return [
            Failure(Refused, when=only),
            Failure("bad", label="bad", when=only),
        ]

    names = ("git", "rsync")
    one = SimpleNamespace(run=nothing)
    each = SimpleNamespace(
        git=lambda name: f"did {name}", rsync=lambda name: f"did {name}"
    )
    of_one = [
        Patch(
            one.run,
            failures=[
                failure for name in names for failure in failures(name, told=True)
            ],
        )
    ]
    of_each = [
        Patch(getattr(each, name), failures=failures(name, told=False))
        for name in names
    ]

    def runs(start: Callable[[str], object], patches: Sequence[Patch]) -> list[object]:
        def target() -> object:
            try:
                return program(start)
            except Refused:
                return "refused"

        return [
            (
                [
                    (call.args, call.failure and call.failure.label)
                    for call in result.calls()
                ],
                result.return_value,
            )
            for result in run(target, patches)
        ]

    split = runs(lambda name: getattr(each, name)(name), of_each)
    assert runs(lambda name: one.run(name), of_one) == split
    assert len(split) > 5


def test_when_is_asked_as_the_call_is_made():
    api = SimpleNamespace(send=lambda batch: None)

    def target() -> int:
        batch = ["a"]
        try:
            api.send(batch)
        except Refused:
            return 0
        batch.clear()
        return 1

    runs = run(target, [Patch(api.send, failures=[Failure(Refused, when=bool)])])

    assert [result.return_value for result in runs] == [1, 0]


def test_a_when_that_holds_for_no_call_is_told():
    api = SimpleNamespace(run=nothing)
    never = Failure(Refused, when=lambda name: name == "rsnyc")

    with pytest.raises(NoCallToFailError, match="the `when` of no failure held"):
        list(
            run(
                lambda: once(lambda name: api.run(name)),
                [Patch(api.run, failures=[never])],
            )
        )


def test_a_when_that_raises_ends_the_runs_even_if_the_code_catches_it():
    api = SimpleNamespace(run=nothing)

    def target() -> None:
        try:
            api.run("git")
        except TypeError:
            return

    wrong = Failure(Refused, when=lambda: True)

    with pytest.raises(TypeError, match="takes 0 positional arguments") as caught:
        list(run(target, [Patch(api.run, failures=[wrong])]))

    assert (
        "raised by the `when` of a failure of test_when.nothing"
        in (caught.value.__notes__[0])
    )


def test_a_call_whose_arguments_no_longer_fit_the_when_makes_the_runs_differ():
    api = SimpleNamespace(run=nothing)
    names = itertools.cycle(["rsync", "git"])
    fails = Failure(Refused, when=lambda name: name == "rsync")

    with pytest.raises(InconsistentCallsError, match="its arguments were others"):
        list(run(lambda: api.run(next(names)), [Patch(api.run, failures=[fails])]))
