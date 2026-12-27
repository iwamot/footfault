"""What someone who guesses at the interface is told."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, run


class Refused(Exception):
    pass


class Needy(Exception):
    def __init__(self, message: str, *, code: int) -> None:
        super().__init__(message, code)


@pytest.mark.parametrize("label", [None, "needy"])
def test_an_exception_that_takes_arguments_is_told_how_to_be_given(label: str | None):
    with pytest.raises(TypeError) as caught:
        Failure(Needy, label=label)

    assert "`Failure(Needy(...))`" in caught.value.__notes__[0]


def untyped(made: Callable[..., object]) -> Callable[..., object]:
    """As code that is not type-checked can call it."""
    return made


@pytest.mark.parametrize("given", [[OSError], Failure(OSError), [Refused("x")]])
def test_failures_that_are_not_ones_are_told_how_to_be_given(given: object):
    with pytest.raises(TypeError, match=r"failures=\[Failure\(OSError\)\]` does"):
        untyped(Patch)(print, failures=given)


def test_a_call_that_nothing_holds_is_told_to_be_given_as_the_code_calls_it():
    with pytest.raises(ValueError, match="finds nothing that holds <function"):
        next(run(lambda: None, [Patch(lambda: None)]))


def test_one_function_under_two_names_is_told_to_be_one_call():
    api = SimpleNamespace(get=lambda: None)
    api.fetch = api.get

    with pytest.raises(ValueError, match="more than once"):
        next(run(api.get, [Patch(api.get), Patch(api.fetch)]))


def test_asking_for_a_patch_by_its_name_is_told_what_to_give():
    api = SimpleNamespace(get=lambda: None)
    result = next(run(lambda: api.get(), [Patch(api.get)]))

    with pytest.raises(
        ValueError, match="is 'get'. Those given are SimpleNamespace.get: "
    ):
        untyped(result.failed_calls)(to="get")
