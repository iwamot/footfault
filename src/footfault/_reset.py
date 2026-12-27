"""What makes each run start from the same state: fakes put back as they were, and
functions called."""

from __future__ import annotations

import asyncio
import collections
import functools
import inspect
import queue
import sys
import threading
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from types import MemberDescriptorType, ModuleType, SimpleNamespace
from typing import TypeGuard

# Those of Python's own classes whose instances hold what they were given, and
# nothing of the process.
_HOLDERS = (
    SimpleNamespace,
    asyncio.Event,
    asyncio.Lock,
    asyncio.Queue,
    asyncio.Semaphore,
    collections.UserDict,
    collections.UserList,
    queue.Queue,
    threading.Event,
    threading.Semaphore,
)
_CONTAINERS = (dict, list, set, deque, bytearray)
# These cannot change, but what is in them can.
_FIXED = (tuple, frozenset)
# These have attributes, but those are not what a run changes.
_NOT_FAKES = (type, ModuleType, functools._lru_cache_wrapper)


def resetting(
    given: Sequence[object], is_code: Callable[[str], bool]
) -> list[Callable[[], object]]:
    """
    What to call ahead of a run, in order: the functions given, and what puts the
    other things given back as they are now. `is_code` tells of a file whether it is
    of the code and its tests.
    """
    if not isinstance(given, Sequence) or isinstance(given, str | bytes):
        raise TypeError(
            "`reset` takes a list of what to put back, as `reset=[bucket]` does, and"
            f" not {given!r}."
        )
    steps: list[Callable[[], object]] = []
    # Things next to each other are put back at once.
    things: list[object] = []
    for each in given:
        if not _is_function(each):
            things.append(each)
            continue
        if things:
            steps.append(_putting_back(things, is_code))
            things = []
        steps.append(each)
    if things:
        steps.append(_putting_back(things, is_code))
    return steps


def _is_function(each: object) -> TypeGuard[Callable[[], object]]:
    """Whether it is called rather than put back. A fake that can be called is put
    back. A function with a cache is neither: to call it would clear nothing."""
    return (
        inspect.isroutine(each) or isinstance(each, functools.partial)
    ) and not isinstance(each, functools._lru_cache_wrapper)


def _putting_back(
    given: Sequence[object], is_code: Callable[[str], bool]
) -> Callable[[], None]:
    """
    What puts the things given back as they are now, each time it is called.

    What is put back is what each thing holds: the items of a list, dict, set,
    deque or bytearray, and the attributes of any other object. The same goes
    for what those hold in turn, except for objects of a library's classes and
    of most of Python's own, such as a client or a logger: they stay as they
    are, unless given themselves. Every object stays the one it is, so whatever
    else refers to it sees it put back too.
    """
    code: dict[type, bool] = {}
    for each in given:
        if isinstance(each, _NOT_FAKES) or not (
            isinstance(each, _CONTAINERS) or _has_attributes(each)
        ):
            what = getattr(each, "__name__", None) or f"A {type(each).__name__}"
            raise TypeError(
                f"{what} holds nothing that can be put back. Give the fake, list,"
                " dict or set that a run changes. For anything else, such as a"
                " cache, give a function that clears it, as"
                " `lookup.cache_clear`."
            )
    # Attributes are put back first: a set or dict finds its place for an object
    # by what the object holds.
    attributes: list[Callable[[], None]] = []
    items: list[Callable[[], None]] = []
    # Kept as well as their ids, so that no other object gets one of those.
    seen: dict[int, object] = {}
    left = [(type(each).__name__, each, True) for each in given]
    while left:
        path, each, itself = left.pop()
        if id(each) in seen:
            continue
        container = isinstance(each, (*_CONTAINERS, *_FIXED))
        holds = container or _is_a_holder(each, code, is_code)
        if not holds and isinstance(each, Iterator | AsyncIterator):
            raise TypeError(
                f"{path} is a {type(each).__name__}, which cannot go back to where"
                " it was. Keep a number, or a list and a position in it, instead."
            )
        if not holds and not itself:
            continue
        seen[id(each)] = each
        if container:
            put, held = _items(each)
            items.append(put)
            left += [(path, value, False) for value in held]
        if _has_attributes(each):
            put, named = _attributes(each)
            attributes.append(put)
            left += [(f"{path}.{name}", value, False) for name, value in named.items()]

    def put_back() -> None:
        for put in (*attributes, *items):
            put()

    return put_back


def _is_a_holder(
    each: object, code: dict[type, bool], is_code: Callable[[str], bool]
) -> bool:
    """Whether what an object holds is looked into where it is held itself."""
    if isinstance(each, type):
        return False
    kind = type(each)
    if kind not in code:
        module = sys.modules.get(kind.__module__)
        file = getattr(module, "__file__", None)
        code[kind] = (
            kind.__module__ not in sys.builtin_module_names
            if file is None
            else is_code(file)
        )
    return code[kind] or isinstance(each, _HOLDERS)


# What a class of its own makes of these methods, such as noting each change, is
# passed by: the ones of Python's class are called.


def _items(each: object) -> tuple[Callable[[], None], list[object]]:
    """What puts the items of a container back, and those it has."""
    if isinstance(each, OrderedDict):
        pairs = list(OrderedDict.items(each))

        def put_in_order() -> None:
            OrderedDict.clear(each)
            for key, value in pairs:
                OrderedDict.__setitem__(each, key, value)

        return put_in_order, [part for pair in pairs for part in pair]
    if isinstance(each, dict):
        kept = dict(dict.items(each))

        def put_pairs() -> None:
            dict.clear(each)
            dict.update(each, kept)

        return put_pairs, [*kept, *kept.values()]
    if isinstance(each, set):
        members = set(set.__iter__(each))

        def put_members() -> None:
            set.clear(each)
            set.update(each, members)

        return put_members, list(members)
    if isinstance(each, deque):
        queued = list(deque.__iter__(each))

        def put_queued() -> None:
            deque.clear(each)
            deque.extend(each, queued)

        return put_queued, queued
    if isinstance(each, list):
        listed = list(list.__iter__(each))
        return lambda: list.__setitem__(each, slice(None), listed), listed
    if isinstance(each, bytearray):
        data = bytes(each)
        return lambda: bytearray.__setitem__(each, slice(None), data), []
    fixed = isinstance(each, _FIXED)
    return lambda: None, list(each) if fixed else []


def _slots(each: object) -> list[MemberDescriptorType]:
    return [
        slot
        for kind in type(each).__mro__
        if "__slots__" in vars(kind)
        for slot in vars(kind).values()
        if isinstance(slot, MemberDescriptorType)
    ]


def _has_attributes(each: object) -> bool:
    return hasattr(each, "__dict__") or bool(_slots(each))


def _attributes(each: object) -> tuple[Callable[[], None], dict[str, object]]:
    """What puts the attributes of an object back, and those it has."""
    held: dict[str, object] = getattr(each, "__dict__", {})
    kept = dict(held)
    slots = _slots(each)
    filled = [(slot, slot.__get__(each)) for slot in slots if _is_filled(slot, each)]

    def put() -> None:
        held = getattr(each, "__dict__", None)
        if held is not None:
            held.clear()
            held.update(kept)
        for slot in slots:
            if _is_filled(slot, each):
                slot.__delete__(each)
        for slot, value in filled:
            slot.__set__(each, value)

    return put, {**kept, **{slot.__name__: value for slot, value in filled}}


def _is_filled(slot: MemberDescriptorType, each: object) -> bool:
    try:
        slot.__get__(each)
    except AttributeError:
        return False
    return True
