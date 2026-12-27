"""Where a call is held: every place code can reach it by an attribute."""

from __future__ import annotations

import gc
import inspect
import sys
from collections.abc import Iterable, Mapping, Sequence
from functools import partial, partialmethod
from types import (
    BuiltinMethodType,
    CellType,
    FrameType,
    FunctionType,
    MemberDescriptorType,
    MethodDescriptorType,
    MethodType,
    MethodWrapperType,
    ModuleType,
    WrapperDescriptorType,
)
from typing import cast

# The object that holds a call, and the attribute it is held under.
Holder = tuple[object, str]

# The modules whose names code uses for what Python keeps in others.
_KNOWN_AS = {"posix": "os", "nt": "os", "_io": "builtins"}

# What has a call without being asked for it by an attribute: a function keeps
# there what it wraps.
_NO_HOLDERS = (
    FunctionType,
    MethodType,
    BuiltinMethodType,
    FrameType,
    CellType,
    partial,
    tuple,
    list,
    set,
    frozenset,
)

# The flag of a type that is written in C and cannot be changed.
IMMUTABLE_TYPE = 1 << 8

# What a class written in C holds as its methods.
WRITTEN_IN_C = (MethodDescriptorType, WrapperDescriptorType)

_METHODS = (MethodType, BuiltinMethodType, MethodWrapperType)


def holders(calls: Sequence[object]) -> list[list[Holder]]:
    """
    The places that hold each of `calls`: attributes of modules, of classes, and
    of instances. The first is the one to name the call by.

    What refers to a call is asked of the garbage collector, for all of them at
    once, as each time it looks through everything there is.
    """
    made = [_partial_method(call) for call in calls]
    # What is held is the partial method, which makes a call each time.
    sought = [call if by is None else by for call, by in zip(calls, made, strict=True)]
    bound = [bound_to(call) for call in calls]
    near = _referrers([*sought, *(it for it in bound if it is not None)])
    # Each place that holds a method holds one of its own.
    same: dict[int, list[object]] = {id(each): [each] for each in sought}
    for found in near:
        for each in sought:
            if found is not each and (
                (type(found) in _METHODS and is_same_call(found, each))
                or (
                    isinstance(found, staticmethod | classmethod)
                    and found.__func__ is each
                )
            ):
                same[id(each)].append(found)
    near += _referrers([each for alike in same.values() for each in alike[1:]])
    places = _attributes(near, {id(each) for held in same.values() for each in held})
    given: list[list[Holder]] = []
    for call, each, by, it in zip(calls, sought, made, bound, strict=True):
        held = [place for one in same[id(each)] for place in places.get(id(one), ())]
        if by is not None and it is not None:
            given.append([(it, name) for _, name in held if _has(it, name, by)][:1])
            continue
        first = _of_method(call)
        others = _best_first(call, [*held, *_inherited(call)])
        # What cannot be changed names it only where nothing else holds it, as
        # `append` of a list given as the `log` of something.
        given.append([*others, *first] if first and is_fixed(it) else [*first, *others])
    return given


def _partial_method(call: object) -> partialmethod[object] | None:
    """The `functools.partialmethod` that made `call`, if one did."""
    function = getattr(call, "__func__", None) if type(call) is MethodType else call
    if type(function) is FunctionType:
        for name in ("__partialmethod__", "_partialmethod"):
            by = vars(function).get(name)
            if isinstance(by, partialmethod):
                return by
    if type(call) is not partial:
        return None
    function = getattr(call.func, "__func__", call.func)
    # Around the function there may be a static method, and the partial method
    # may keep either in its dict.
    near = _referrers([function])
    near += _referrers(
        [it for it in near if isinstance(it, staticmethod | classmethod)]
    )
    near += _referrers([it for it in near if type(it) is dict])
    for by in near:
        if (
            isinstance(by, partialmethod)
            and by.args == call.args
            and by.keywords == call.keywords
        ):
            return by
    return None


def _has(owner: object, name: str, held: object) -> bool:
    """Whether `held` is what the class of `owner`, or `owner` where that is a
    class, has under `name`."""
    kind = owner if isinstance(owner, type) else type(owner)
    return inspect.getattr_static(kind, name, None) is held


def bound_to(call: object) -> object | None:
    """The instance or class that `call` is a method of, if it is one."""
    # By its type, since a mock can say that it is of another class.
    if type(call) is partial:
        # A partial method leaves there what it is of.
        return own(call).get("__self__")
    if type(call) not in _METHODS:
        return None
    bound = cast("MethodType", call).__self__
    # A function written in C is bound to its module, or to nothing.
    return None if isinstance(bound, ModuleType) else bound


def is_fixed(owner: object) -> bool:
    """Whether Python lets no one change `owner`, or the type it is of."""
    kind = owner if isinstance(owner, type) else type(owner)
    return bool(kind.__flags__ & IMMUTABLE_TYPE)


def is_same_call(one: object, other: object) -> bool:
    """Whether `one` and `other` are the same call, without asking either:
    a method is got anew each time, bound to the same object."""
    if type(one) is MethodType and type(other) is MethodType:
        return one.__self__ is other.__self__ and one.__func__ is other.__func__
    if type(one) is type(other) and type(one) in (BuiltinMethodType, MethodWrapperType):
        method, same = cast("BuiltinMethodType", one), cast("BuiltinMethodType", other)
        return method.__self__ is same.__self__ and method.__name__ == same.__name__
    return one is other


def is_same_method(one: object, other: object) -> bool:
    """Whether they are the same call, or a partial method of the same object, which
    makes a call each time it is asked for."""
    if is_same_call(one, other):
        return True
    by = _partial_method(one)
    return (
        by is not None
        and by is _partial_method(other)
        and bound_to(one) is bound_to(other)
    )


def own(thing: object) -> Mapping[str, object]:
    """What `thing` holds itself, read past any code of its own."""
    try:
        held: Mapping[str, object] = object.__getattribute__(thing, "__dict__")
    except AttributeError:
        return {}
    return held


def _referrers(things: Sequence[object]) -> list[object]:
    return gc.get_referrers(*things) if things else []


def _attributes(near: Iterable[object], wanted: set[int]) -> dict[int, list[Holder]]:
    """The attributes that are one of `wanted`, by its id, of what is in `near` or
    has one of its dicts."""
    modules = {
        id(vars(module)): module
        for module in list(sys.modules.values())
        if isinstance(module, ModuleType)
    }
    owners: dict[int, object] = {}
    dicts: list[dict[object, object]] = []
    for found in near:
        module = modules.get(id(found))
        if module is not None:
            owners[id(module)] = module
        elif isinstance(found, dict):
            dicts.append(found)
        else:
            owners[id(found)] = found
    around = _referrers(dicts)
    owners.update((id(owner), owner) for owner in around)
    places: dict[int, list[Holder]] = {}

    def add(owner: object, name: str, held: object) -> None:
        places.setdefault(id(held), []).append((owner, name))

    attributes = {
        id(own(owner)) if type(own(owner)) is dict else id(owner)
        for owner in owners.values()
    }
    for owner in owners.values():
        if _can_hold(owner):
            for name, held in _held_by(owner):
                if id(held) in wanted:
                    add(owner, name, held)
    # Some objects keep what they give as attributes among items: their own, or
    # those of a dict they have, as a mock does.
    items = [
        (name, held)
        for each in dicts
        if id(each) not in attributes
        for name, held in list(each.items())
        if type(name) is str and id(held) in wanted
    ]
    if items:
        around += [*dicts, *_referrers([it for it in around if type(it) is dict])]
        for owner in {id(owner): owner for owner in around}.values():
            if _can_hold(owner) and _makes_up(owner):
                for name, held in items:
                    if _given(owner, name) is held and name not in own(owner):
                        add(owner, name, held)
    return places


def _can_hold(owner: object) -> bool:
    return not isinstance(owner, _NO_HOLDERS) and not _is_footfaults(owner)


def _makes_up(owner: object) -> bool:
    """Whether code of its own gives attributes of `owner`."""
    return inspect.getattr_static(type(owner), "__getattr__", None) is not None


def _is_footfaults(owner: object) -> bool:
    named = owner if isinstance(owner, type | ModuleType) else type(owner)
    module = own(named).get(
        "__name__" if isinstance(named, ModuleType) else "__module__"
    )
    return isinstance(module, str) and module.partition(".")[0] == "footfault"


def _held_by(owner: object) -> Iterable[tuple[str, object]]:
    yield from [
        (name, held) for name, held in list(own(owner).items()) if type(name) is str
    ]
    if isinstance(owner, type | ModuleType):
        return
    for kind in type(owner).__mro__:
        for name, slot in list(vars(kind).items()):
            if type(slot) is MemberDescriptorType:
                try:
                    yield name, slot.__get__(owner, type(owner))
                except AttributeError:
                    continue


def _inherited(call: object) -> Iterable[Holder]:
    """The classes that inherit a method written in C, where Python lets no one
    change the class it is of, as `socket.socket` does `connect`."""
    if not isinstance(call, WRITTEN_IN_C) or not is_fixed(call.__objclass__):
        return
    name = call.__name__
    kinds = [call.__objclass__]
    while kinds:
        kind = kinds.pop()
        if inspect.getattr_static(kind, name, None) is not call:
            continue
        if is_fixed(kind):
            yield kind, name
            kinds += type.__subclasses__(kind)
        elif not _is_footfaults(kind):
            yield kind, name


def _of_method(call: object) -> list[Holder]:
    """The object that `call` is a method of, by each name it has there."""
    bound = bound_to(call)
    if bound is None:
        return []
    named = _text(call, "__name__")
    function = getattr(call, "__func__", None)
    kinds = [*type(bound).__mro__]
    if isinstance(bound, type):
        kinds = [*bound.__mro__, *kinds]
    names = {named: None} if named else {}
    for kind in kinds:
        for name, held in list(vars(kind).items()):
            under = getattr(held, "__func__", held)
            if (
                under is function
                if function is not None
                else isinstance(held, WRITTEN_IN_C) and held.__name__ == named
            ):
                names[name] = None
    return [(bound, name) for name in names if is_same_call(_given(bound, name), call)]


def _given(owner: object, name: str) -> object:
    try:
        return getattr(owner, name)
    except (AttributeError, LookupError):
        return None


def _best_first(call: object, held: list[Holder]) -> list[Holder]:
    """`held` with the place code would name `call` by first: where it is
    defined, or else a module that gives it under its name, or else a class."""
    module = _text(call, "__module__")
    module = _package(_KNOWN_AS.get(module, module))
    name = _text(call, "__name__")
    path = _text(call, "__qualname__")

    def rank(holder: Holder) -> tuple[bool, bool, bool, bool, int, str]:
        owner, under = holder
        kind = isinstance(owner, type)
        said = _text(owner, "__name__")
        inside = kind and path.endswith(f"{_text(owner, '__qualname__')}.{under}")
        # A package often gives what a module inside it defines.
        same = (
            isinstance(owner, ModuleType) and under == name and _package(said) == module
        )
        return (
            kind and is_fixed(owner),
            not (inside or same),
            not isinstance(owner, ModuleType),
            not kind,
            said.count(".") + said.startswith("_"),
            f"{said}.{under}",
        )

    return sorted(held, key=rank)


def _package(module: str) -> str:
    """The package a module is of; what `_sqlite3` defines is that of `sqlite3`."""
    return module.partition(".")[0].lstrip("_")


def _text(thing: object, name: str) -> str:
    """The text `thing` has under `name`, unless only code of its own gives one."""
    if inspect.getattr_static(thing, name, None) is None:
        return ""
    given = _given(thing, name)
    return given if isinstance(given, str) else ""
