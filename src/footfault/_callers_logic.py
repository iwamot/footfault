"""Who makes a call, and how what is called gives its result, from what was found
out about both."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from contextlib import suppress
from functools import partial
from types import BuiltinMethodType, MethodType, MethodWrapperType
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from footfault._runs import Patch

# What reading an attribute that is not there raises. Objects that keep items as
# attributes often raise as for an item.
_NOT_THERE = (AttributeError, LookupError)

# The packages of the tools that Python calls at each line of the code: those that
# measure coverage, and debuggers.
_TOOLS = ("coverage", "bdb", "pdb", "pydevd", "_pydevd_bundle", "debugpy")


class _Caller(NamedTuple):
    """A function under way as a call is made."""

    # Named by the module its code is in.
    module: object = None
    is_code: bool = False
    # Whether it is one of the calls, or what the test gives to answer or fail one.
    is_outsider: bool = False
    is_footfaults: bool = False
    # Whether it is where footfault makes a run.
    is_run: bool = False
    # The patch that a function of footfault's stands in for.
    patch: Patch | None = None


def _called_by_a_patch(callers: Iterable[_Caller]) -> Patch | None:
    """The patch that makes the call `callers` are making, the nearest first, if one
    does: what it does to answer or to fail is outside the code, unlike what it calls
    back."""
    for nth, caller in enumerate(callers):
        if caller.is_run or caller.patch is not None:
            return caller.patch
        if caller.is_code and (nth > 0 or not caller.is_outsider):
            return None
    return None


def _got_there_by_a_tool(callers: Iterable[_Caller]) -> bool:
    """Whether it is a tool, rather than the code, that got to the nearest of
    `callers`."""
    for caller in callers:
        if caller.is_code:
            return False
        if isinstance(caller.module, str) and caller.module.partition(".")[0] in _TOOLS:
            return True
        if caller.is_footfaults:
            return False
    return False


# How calling something gives what it gives: item by item as it is awaited, once it
# is awaited, item by item, or at once.
_Gives = Literal["stream", "awaited", "items", "at once"]

_KINDS: tuple[tuple[_Gives, Callable[[object], bool]], ...] = (
    ("stream", inspect.isasyncgenfunction),
    ("awaited", inspect.iscoroutinefunction),
    ("items", inspect.isgeneratorfunction),
)


def _how_it_gives(call: object) -> tuple[_Gives, bool]:
    """How `call` gives what it gives, and whether only its class says so.

    An object whose class makes calling it `async def` is not one itself."""
    # What a partial calls is what it gives, so it is looked at instead.
    called = call
    while type(called) is partial:
        called = called.func
    for gives, is_kind in _KINDS:
        if _says(is_kind, call):
            return gives, False
        if is_kind(type(called).__call__):
            return gives, True
    return "at once", False


def _says(kind: Callable[[object], bool], call: object) -> bool:
    # Asking reads attributes that calling does not, which an object that
    # makes up its attributes can fail to give.
    with suppress(*_NOT_THERE):
        return kind(call)
    return False


def _reads_as(
    call: Callable[..., object], unrecorded: int
) -> tuple[object, Callable[..., object]]:
    """What a stand-in for `call` has the name of, and what it has the signature of.

    One that is called with what `call` is bound to, which is what is not recorded,
    takes that as what its class holds does."""
    if unrecorded and isinstance(call, MethodType):
        return call.__func__, call.__func__
    if unrecorded and isinstance(call, BuiltinMethodType | MethodWrapperType):
        bound = call.__self__
        held_by = bound if isinstance(bound, type) else type(bound)
        return call, inspect.getattr_static(held_by, call.__name__, call)
    return call, call
