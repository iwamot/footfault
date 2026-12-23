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
        untyped(Boundary)(SimpleNamespace(), "get", failures=given)


def test_a_misspelt_second_failures_is_refused():
    api = SimpleNamespace(get=lambda: None)

    with pytest.raises(ValueError, match="`second_failures` is True, False, or 'all'"):
        untyped(cases)(api.get, [Boundary(api, "get")], second_failures="All")


def test_asking_for_a_boundary_by_what_is_shown_is_told_its_name():
    api = SimpleNamespace(get=lambda: None)
    case = next(cases(lambda: api.get(), [Boundary(api, "get")]))

    with pytest.raises(ValueError, match="have the names 'get'"):
        case.failed("SimpleNamespace.get")
