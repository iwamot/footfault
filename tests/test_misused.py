"""What someone who guesses at the interface is told."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from footfault import Boundary, cases, raises


class Refused(Exception):
    pass


class Needy(Exception):
    def __init__(self, message: str, *, code: int) -> None:
        super().__init__(message, code)


def test_an_exception_that_takes_arguments_is_told_how_to_be_given():
    with pytest.raises(TypeError) as caught:
        untyped(raises)(Needy)

    assert "raises(lambda: Needy(...))" in caught.value.__notes__[0]


def test_an_exception_in_place_of_what_makes_it_is_told_how_to_be_given():
    with pytest.raises(TypeError, match=r"raises\(lambda: Refused\('x'\)\)"):
        untyped(raises)(Refused("x"))


def untyped(made: Callable[..., object]) -> Callable[..., object]:
    """As code that is not type-checked can call it."""
    return made


@pytest.mark.parametrize("given", [[OSError], raises(OSError), [Refused("x")]])
def test_failures_that_are_not_ones_are_told_how_to_be_given(given: object):
    with pytest.raises(TypeError, match=r"as `failures=\[raises\(OSError\)\]` does"):
        untyped(Boundary)(print, failures=given)


def test_a_call_that_nothing_holds_is_told_to_be_given_as_the_code_calls_it():
    with pytest.raises(ValueError, match="finds nothing that holds <function"):
        next(cases(lambda: None, [Boundary(lambda: None)]))


def test_one_function_under_two_names_is_told_to_be_one_call():
    api = SimpleNamespace(get=lambda: None)
    api.fetch = api.get

    with pytest.raises(ValueError, match="more than once"):
        next(cases(api.get, [Boundary(api.get), Boundary(api.fetch)]))


def test_asking_for_a_boundary_by_what_is_shown_is_told_its_name():
    api = SimpleNamespace(get=lambda: None)
    case = next(cases(lambda: api.get(), [Boundary(api.get)]))

    with pytest.raises(ValueError, match="have the names 'get'"):
        case.failed("SimpleNamespace.get")
