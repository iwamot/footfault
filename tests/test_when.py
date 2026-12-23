"""Failures of only the calls their `when` holds for."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Literal

import pytest

from footfault import (
    Boundary,
    Failure,
    NoBoundaryCalled,
    RunsDiffer,
    cases,
    raises,
    returns,
)


class Refused(Exception):
    pass


def nothing(name: str) -> str:
    return f"did {name}"


def once(run: Callable[[str], object]) -> object:
    return [run("git"), run("rsync"), run("git")]


def retried(run: Callable[[str], object]) -> object:
    done: list[object] = []
    for name in ("git", "rsync", "rsync"):
        for _ in range(3):
            try:
                done.append(run(name))
            except Refused:
                done.append(f"{name} refused")
            else:
                break
    return done


def undone(run: Callable[[str], object]) -> object:
    try:
        return [run("rsync"), run("git"), run("rsync")]
    except Refused:
        try:
            return [run("git"), run("git"), run("rsync")]
        except Refused:
            return "not undone"


@pytest.mark.parametrize("second", [False, True, "all"])
@pytest.mark.parametrize("lasting", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("program", [once, retried, undone])
def test_programs_run_by_one_function_fail_as_functions_of_their_own_would(
    program: Callable[[Callable[[str], object]], object],
    answered: bool,
    lasting: tuple[bool, bool],
    second: Literal["all"] | bool,
):
    """One function that runs two programs, whose failures say which program
    they are of, against a function for each."""

    def failures(name: str, lasts: bool, *, told: bool) -> list[Failure]:
        def when(given: str) -> bool:
            return given == name

        only = when if told else None
        return [
            raises(Refused, lasting=lasts, answered=answered, when=only),
            returns("bad", lambda: "bad", lasting=lasts, answered=answered, when=only),
        ]

    names = dict(zip(("git", "rsync"), lasting, strict=True))
    one = SimpleNamespace(run=nothing)
    each = SimpleNamespace(git=nothing, rsync=nothing)
    of_one = [
        Boundary(
            one,
            "run",
            failures=[
                failure
                for name, lasts in names.items()
                for failure in failures(name, lasts, told=True)
            ],
        )
    ]
    of_each = [
        Boundary(each, name, failures=failures(name, lasts, told=False))
        for name, lasts in names.items()
    ]

    def runs(
        run: Callable[[str], object], boundaries: Sequence[Boundary]
    ) -> list[object]:
        def target() -> object:
            try:
                return program(run)
            except Refused:
                return "refused"

        return [
            (
                case.failed_at,
                case.then_at,
                [
                    (call.args, call.failure and call.failure.label)
                    for call in case.calls
                ],
                case.result,
            )
            for case in cases(target, boundaries, second_failures=second)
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

    runs = cases(target, [Boundary(api, "send", failures=[raises(Refused, when=bool)])])

    assert [case.result for case in runs] == [1, 0]


def test_a_when_that_holds_for_no_call_is_told():
    api = SimpleNamespace(run=nothing)
    never = raises(Refused, when=lambda name: name == "rsnyc")

    with pytest.raises(NoBoundaryCalled, match="the `when` of no failure held"):
        list(
            cases(
                lambda: once(lambda name: api.run(name)),
                [Boundary(api, "run", failures=[never])],
            )
        )


def test_a_when_that_raises_ends_the_runs_even_if_the_code_catches_it():
    api = SimpleNamespace(run=nothing)

    def target() -> None:
        try:
            api.run("git")
        except TypeError:
            return

    wrong = raises(Refused, when=lambda: True)

    with pytest.raises(TypeError, match="takes 0 positional arguments") as caught:
        list(cases(target, [Boundary(api, "run", failures=[wrong])]))

    assert (
        "raised by the `when` of a failure of SimpleNamespace.run"
        in (caught.value.__notes__[0])
    )


def test_a_call_whose_arguments_no_longer_fit_the_when_makes_the_runs_differ():
    api = SimpleNamespace(run=nothing)
    names = itertools.cycle(["rsync", "git"])
    fails = raises(Refused, when=lambda name: name == "rsync")

    with pytest.raises(RunsDiffer, match="its arguments were others"):
        list(
            cases(
                lambda: api.run(next(names)), [Boundary(api, "run", failures=[fails])]
            )
        )
