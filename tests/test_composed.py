"""Programs composed of all that is supported, each against a reference that
does not use footfault.

In the reference a call is failed by hand: the call itself, or a fake written
out here, raises the time it is told to. Each program is made from a number,
so every run of the tests tries the same ones. After a change to how calls are
replaced or planned, and before a release, try many more:

    FOOTFAULT_PROGRAMS=20000 uv run pytest tests/test_composed.py
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import hashlib
import inspect
import itertools
import os
import sys
import weakref
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import ParamSpec, TypeVar

import pytest

from footfault import Boundary, Failure, NoBoundaryCalled, cases, raises, returns

_P = ParamSpec("_P")
_T = TypeVar("_T")

PROGRAMS = range(int(os.environ.get("FOOTFAULT_PROGRAMS", "400")))


class Choices:
    """Choices spread evenly, the same ones each time for a number."""

    def __init__(self, number: int) -> None:
        self.left = int.from_bytes(hashlib.sha512(str(number).encode()).digest())

    def of(self, options: Sequence[_T]) -> _T:
        self.left, chosen = divmod(self.left, len(options))
        return options[chosen]


class Refused(Exception):
    pass


class Broken(Exception):
    """Raised by an answer, not by a failure."""


async def used(call: Callable[..., object], *args: object) -> object:
    """What a call gives, awaited or read to its end."""
    given = call(*args)
    if isinstance(given, AsyncIterator):
        return [item async for item in given]
    return await given if inspect.isawaitable(given) else given


# How a call is held and what code does with it: that it is replaced shows in
# nothing but the calls that fail.

READ = "read"
KEPT = "kept"
# Kinds of which a class decides what is kept in an instance.
DATA = ("property", "slot", "descriptor", "cached_property")
KINDS = ("function", "classmethod", "staticmethod", "partialmethod", "metaclass", *DATA)
STYLES = ("sync", "async", "stream")
INSTANCES = ("top", "middle", "bottom")
STEPS = (
    "call",
    "call twice",
    "call by super",
    "compare",
    "bound to",
    "keep weakly",
    "inspect",
    "has",
    "set",
    "delete",
    "share",
    "copy",
)


def get(owner: object) -> Callable[..., object]:
    return getattr(owner, READ)


class Descriptor:
    def __get__(self, instance: object, owner: type) -> object:
        return self if instance is None else getattr(instance, KEPT)

    def __set__(self, instance: object, value: object) -> None:
        setattr(instance, KEPT, value)

    def __delete__(self, instance: object) -> None:
        delattr(instance, KEPT)


class World:
    """Three classes, one under the other, and an instance of each."""

    def __init__(self, kind: str, style: str) -> None:
        self.kind = kind
        self.made = 0
        self.fails_at: int | None = None
        self.real = self.body(style, "real", counts=True)
        # What an instance is given in its place is a call to the boundary of
        # its class only where the class decides what is kept.
        self.other = self.body(style, "other", counts=kind in DATA)
        self.owners = self.held_by_classes()
        self.reset()

    def body(self, style: str, label: str, *, counts: bool) -> Callable[..., object]:
        def said(args: tuple[object, ...]) -> object:
            if counts:
                self.made += 1
                if self.made - 1 == self.fails_at:
                    raise Refused
            return (label, *map(self.named, args))

        def sync(*args: object) -> object:
            return said(args)

        async def awaited(*args: object) -> object:
            return said(args)

        async def stream(*args: object) -> AsyncIterator[object]:
            yield said(args)
            said(args)

        return {"sync": sync, "async": awaited, "stream": stream}[style]

    def held_by_classes(self) -> dict[str, object]:
        real = self.real
        metaclass = type
        slots: dict[str, object] = {}
        holds: dict[str, object] = {}
        if self.kind == "slot":
            slots = {"__slots__": ()}
            holds = {"__slots__": (READ, "__weakref__")}
        elif self.kind == "metaclass":
            metaclass = type("Meta", (type,), {READ: real})
        else:
            cached = functools.cached_property(lambda owner: real)
            cached.__set_name__(object, READ)
            holds[READ] = {
                "function": real,
                "classmethod": classmethod(real),
                "staticmethod": staticmethod(real),
                "partialmethod": functools.partialmethod(real, 1),
                "property": property(
                    lambda owner: getattr(owner, KEPT),
                    lambda owner, value: setattr(owner, KEPT, value),
                    lambda owner: delattr(owner, KEPT),
                ),
                "descriptor": Descriptor(),
                "cached_property": cached,
            }[self.kind]
        top = metaclass("Top", (), holds)
        middle = metaclass("Middle", (top,), slots)
        bottom = metaclass("Bottom", (middle,), slots)
        found_above = functools.partial(super, bottom, lowest := bottom())
        self.by_super = lambda: get(found_above())
        return {
            "Top": top,
            "Middle": middle,
            "top": top(),
            "middle": middle(),
            "bottom": lowest,
        }

    def named(self, given: object) -> object:
        for name, owner in self.owners.items():
            if owner is given:
                return name
        return given if isinstance(given, int | str) else type(given).__name__

    def reset(self) -> None:
        self.made = 0
        for name, owner in self.owners.items():
            if not name.islower():
                continue
            if self.kind in ("property", "descriptor", "slot"):
                setattr(owner, READ, self.real)
            else:
                vars(owner).pop(READ, None)

    def state(self) -> dict[str, list[object]]:
        """What each class and each instance holds itself."""
        return {
            name: [vars(owner).get(READ), vars(owner).get(KEPT)]
            if hasattr(owner, "__dict__")
            else [getattr(owner, READ, None)]
            for name, owner in self.owners.items()
        }

    async def step(self, does: str, on: str) -> object:
        owner = self.owners[on]
        of_class = isinstance(owner, type)
        match does:
            case "call":
                return await used(get(owner), "a")
            case "call twice":
                call = get(owner)
                return [await used(call, "a"), await used(call, "a")]
            case "call by super":
                return await used(self.by_super(), "a")
            case "compare":
                return get(owner) == get(owner)
            case "bound to":
                return self.named(getattr(get(owner), "__self__", "nothing"))
            case "keep weakly":
                return weakref.WeakMethod(get(owner))() == get(owner)
            case "inspect":
                call = get(owner)
                return (
                    callable(call),
                    inspect.iscoroutinefunction(call),
                    inspect.isasyncgenfunction(call),
                    str(inspect.signature(call)),
                )
            case "has":
                return hasattr(owner, READ)
            case "set" if not of_class:
                setattr(owner, READ, self.other)
                return await used(get(owner), "a")
            case "delete" if not of_class:
                delattr(owner, READ)
            case "share":
                taker = self.owners["middle" if on == "top" else "top"]
                setattr(taker, READ, get(owner))
                return await used(get(taker), "a")
            case "copy" if not of_class and self.kind != "slot":
                return await used(get(copy.copy(owner)), "a")
        return None

    def target(self, program: Sequence[tuple[str, str]]) -> Callable[[], object]:
        async def run() -> list[object]:
            gave: list[object] = []
            for does, on in program:
                try:
                    gave.append(await self.step(does, on))
                except Refused:
                    gave.append("refused")
                except (AttributeError, TypeError, ValueError) as error:
                    gave.append(type(error).__name__)
            return gave

        return lambda: asyncio.run(run())


def told_apart(kind: str, owners: Sequence[str], step: tuple[str, str]) -> bool:
    """Whether code can tell a call is replaced, as footfault does not hide."""
    does, on = step
    if kind == "partialmethod" and does == "compare":
        # Python makes another call each time; a stand-in is the same one.
        return True
    if kind == "partialmethod" and on not in INSTANCES and sys.version_info < (3, 13):
        # Python does not tell what a class gives is awaited or is a stream.
        return True
    # The stand-in an instance holds can be deleted, where what its class holds
    # cannot be, and goes with a copy, bound to the instance copied.
    return does in ("delete", "copy") and on in owners and kind not in DATA[:3]


def owners_of(kind: str) -> list[tuple[str, ...]]:
    """Sets of owners with a boundary, in every order. The topmost class is in
    each, so that every call that counts is one to a boundary."""
    others = ("Middle",) if kind == "metaclass" else ("Middle", *INSTANCES)
    return [
        order
        for size in range(len(others) + 1)
        for chosen in itertools.combinations(others, size)
        for order in itertools.permutations(("Top", *chosen))
    ]


def test_code_sees_a_replaced_call_as_the_real_one_until_it_fails():
    for number in PROGRAMS:
        choices = Choices(number)
        kind, style = choices.of(KINDS), choices.of(STYLES)
        owners = choices.of(owners_of(kind))
        steps = [
            (choices.of(STEPS), choices.of(("Top", "Middle", *INSTANCES)))
            for _ in range(choices.of((1, 2, 3, 4)))
        ]
        program = [step for step in steps if not told_apart(kind, owners, step)]
        world = World(kind, style)
        shown = f"program {number}: {kind}, {style}, boundaries on {owners}, {program}"

        def by_hand(
            fails_at: int | None,
            world: World = world,
            program: Sequence[tuple[str, str]] = program,
        ) -> tuple[object, int, dict[str, list[object]]]:
            world.reset()
            world.fails_at = fails_at
            gave = world.target(program)()
            world.fails_at = None
            return gave, world.made, world.state()

        at_first = world.state()
        happy = by_hand(None)
        expected = [happy, *map(by_hand, range(happy[1]))]
        world.reset()
        boundaries = [
            Boundary(world.owners[name], READ, failures=[raises(Refused)])
            for name in owners
        ]
        runs = cases(world.target(program), boundaries, before=world.reset)
        if not happy[1]:
            with pytest.raises(NoBoundaryCalled):
                next(runs)
            continue

        for case, (gave, made, state) in itertools.zip_longest(runs, expected):
            assert case.result == gave, (shown, case)
            assert len(case.calls) == made, (shown, case)
            # What code took from one and gave to another stays there.
            if all(does != "share" for does, _ in program):
                # An instance with a boundary is as it was before the run.
                changed = state | {
                    name: at_first[name] for name in owners if name in INSTANCES
                }
                assert world.state() == changed, (shown, case)


# What code does with calls of every style, and the ways they fail: each case
# is the run with those failures put in by hand.

CALLS = {
    "read": "sync",
    "write": "sync",
    "break": "sync",
    "fetch": "async",
    "send": "async",
    "count": "async",
    "events": "stream",
    "rows": "stream",
}
CALLED = [name for name, style in CALLS.items() if style != "stream"]
STREAMS = [name for name, style in CALLS.items() if style == "stream"]

FAILURES = [
    failing
    for lasting, answered in itertools.product([False, True], repeat=2)
    for failing in (
        raises(Refused, lasting=lasting, answered=answered),
        returns("bad", lambda: "bad", lasting=lasting, answered=answered),
    )
]


def answers(log: list[str]) -> dict[str, Callable[..., object]]:
    """Answers that log what is done; the one to `count` is a plain value."""

    def sync(name: str) -> object:
        log.append(f"did {name}")
        if name == "break":
            raise Broken
        return "ok"

    async def awaited(name: str) -> object:
        log.append(f"began {name}")
        await asyncio.sleep(0)
        log.append(f"did {name}")
        return "ok"

    async def stream(name: str) -> AsyncGenerator[object, None]:
        log.append(f"opened {name}")
        try:
            for item in range(2):
                log.append(f"sent {item}")
                await asyncio.sleep(0)
                yield item
        finally:
            log.append(f"closed {name}")

    by_style = {"sync": sync, "async": awaited, "stream": stream}
    return {
        name: functools.partial(sync if name == "count" else by_style[style], name)
        for name, style in CALLS.items()
    }


# A call made: its name, its step in a stream, and the failure it met.
Met = tuple[str, int | None, Failure | None]


class ByHand:
    """The calls, with the failures at the positions in `plan` put in."""

    def __init__(self, log: list[str], plan: Sequence[tuple[int, Failure]]) -> None:
        self.answers = answers(log)
        self.plan = plan
        self.made: list[Met] = []

    def meets(self, name: str, step: int | None = None) -> Failure | None:
        at = len(self.made)
        met = None
        for fails_at, failure in self.plan:
            gone = failure.lasting and fails_at < at
            if fails_at == at or (gone and self.made[fails_at][0] == name):
                met = failure
                break
        self.made.append((name, step, met))
        return met

    def call(self, name: str) -> object:
        failure = self.meets(name)
        if failure is None:
            return self.answers[name]()
        if failure.answered:
            self.answers[name]()
        return failure.act()

    async def call_async(self, name: str) -> object:
        failure = self.meets(name)
        if failure is None:
            return await used(self.answers[name])
        if failure.answered:
            await used(self.answers[name])
        return failure.act()

    async def stream(self, name: str) -> AsyncGenerator[object, None]:
        answer = self.answers[name]()
        assert isinstance(answer, AsyncGenerator)
        async with contextlib.aclosing(answer):
            for step in itertools.count():
                failure = self.meets(name, step)
                item = await anext(answer, None)
                if failure is not None:
                    yield failure.act()
                elif item is not None:
                    yield item
                if item is None:
                    return

    def calls(self) -> dict[str, Callable[[], object]]:
        by_style = {
            "sync": self.call,
            "async": self.call_async,
            "stream": self.stream,
        }
        return {
            name: functools.partial(by_style[style], name)
            for name, style in CALLS.items()
        }


class AtOnce(ThreadPoolExecutor):
    """Does what is handed to a thread at once, as `cases` does."""

    def submit(
        self, fn: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs
    ) -> Future[_T]:
        future: Future[_T] = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except (Refused, Broken) as error:
            future.set_exception(error)
        return future


class Step:
    """One thing code does, and what it does to recover when that fails."""

    def __init__(self, choices: Choices, depth: int) -> None:
        kinds = ["call", "call", "read", "read", "thread"]
        if depth < 2:
            kinds += ["together", "cancel"]
        self.does = choices.of(kinds)
        self.name = choices.of(STREAMS if self.does == "read" else CALLED)
        if self.does == "thread":
            self.name = choices.of(["read", "write", "break"])
        self.times = choices.of((1, 2, 3))
        deeper = depth < 2 and choices.of((True, False))
        self.recover = program_of(choices, depth + 1) if deeper else []
        self.parts = (
            [program_of(choices, 2), program_of(choices, 2)]
            if self.does in ("together", "cancel")
            else []
        )

    def __repr__(self) -> str:
        parts = self.parts or (self.name, self.times, self.recover)
        return f"{self.does} {parts}"

    async def run(self, find: Callable[[str], Callable[..., object]], log: list[str]):
        """Do it, with each call looked up as it is made."""
        match self.does:
            case "call":
                for _ in range(self.times):
                    try:
                        log.append(f"got {await used(find(self.name))}")
                        return
                    except (Refused, Broken) as error:
                        log.append(f"caught {type(error).__name__}")
                await run_all(self.recover, find, log)
            case "thread":
                try:
                    log.append(f"got {await asyncio.to_thread(find(self.name))}")
                except (Refused, Broken) as error:
                    log.append(f"caught {type(error).__name__}")
            case "read":
                stream = find(self.name)()
                assert isinstance(stream, AsyncGenerator)
                try:
                    async with contextlib.aclosing(stream):
                        left = self.times
                        async for item in stream:
                            log.append(f"read {item}")
                            left -= 1
                            if not left:
                                break
                except Refused:
                    log.append("caught Refused")
                    await run_all(self.recover, find, log)
            case "together":
                await asyncio.gather(*(run_all(p, find, log) for p in self.parts))
            case "cancel":
                task = asyncio.ensure_future(run_all(self.parts[0], find, log))
                for _ in range(self.times):
                    await asyncio.sleep(0)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                log.append("cancelled" if task.cancelled() else "done")


def program_of(choices: Choices, depth: int = 0) -> list[Step]:
    return [Step(choices, depth) for _ in range(choices.of((1, 2, 3)[: 3 - depth]))]


async def run_all(
    program: Sequence[Step],
    find: Callable[[str], Callable[..., object]],
    log: list[str],
) -> None:
    for step in program:
        await step.run(find, log)


class Service:
    """The calls as code finds them, for footfault to replace."""

    def read(self) -> object: ...

    def write(self) -> object: ...

    async def fetch(self) -> object: ...

    async def send(self) -> object: ...

    async def count(self) -> object: ...

    async def events(self) -> AsyncIterator[object]:
        yield

    async def rows(self) -> AsyncIterator[object]:
        yield


setattr(Service, "break", lambda self: None)

Planned = tuple[tuple[int, Failure], ...]
Run = tuple[Planned, list[str], list[Met]]


def expected_cases(
    program: Sequence[Step], failures: dict[str, list[Failure]]
) -> list[Run]:
    """Every case with one or two failures, in the order promised."""

    def by_hand(*plan: tuple[int, Failure]) -> Run:
        log: list[str] = []
        hand = ByHand(log, plan)

        async def run() -> None:
            asyncio.get_running_loop().set_default_executor(AtOnce())
            await run_all(program, hand.calls().__getitem__, log)

        asyncio.run(run())
        return plan, log, hand.made

    happy = by_hand()
    expected = [happy]
    for at, (name, _, _) in enumerate(happy[2]):
        for failure in failures[name]:
            first = by_hand((at, failure))
            expected.append(first)
            for then_at, (then, _, _) in enumerate(first[2][at + 1 :], at + 1):
                if not (failure.lasting and then == name):
                    expected += [
                        by_hand((at, failure), (then_at, then_failure))
                        for then_failure in failures[then]
                    ]
    return expected


def test_every_case_is_the_run_with_its_failures_put_in_by_hand():
    for number in PROGRAMS:
        choices = Choices(number)
        failures = {
            name: [choices.of(FAILURES)] if choices.of((True, False)) else []
            for name in CALLS
        }
        program = program_of(choices)
        expected = expected_cases(program, failures)
        if not any(failures[name] for name, _, _ in expected[0][2]):
            continue
        log: list[str] = []
        service = Service()
        answer = answers(log)
        boundaries = [
            Boundary(service, name, answer=answer[name], failures=failures[name])
            for name in CALLS
        ]

        async def target(
            program: Sequence[Step] = program,
            service: Service = service,
            log: list[str] = log,
        ) -> list[str]:
            await run_all(program, functools.partial(getattr, service), log)
            return list(log)

        def runs(
            second_failures: bool,
            target: Callable[[], Coroutine[object, object, list[str]]] = target,
            boundaries: Sequence[Boundary] = boundaries,
            log: list[str] = log,
        ) -> list[Run]:
            return [
                (
                    tuple(
                        (at, failure)
                        for at, failure in (
                            (case.failed_at, case.failure),
                            (case.then_at, case.then_failure),
                        )
                        if at is not None and failure is not None
                    ),
                    case.result,
                    [(c.boundary.name, c.step, c.failure) for c in case.calls],
                )
                for case in cases(
                    target,
                    boundaries,
                    before=log.clear,
                    second_failures="all" if second_failures else False,
                )
            ]

        shown = f"program {number}: {program}, {failures}"
        assert runs(second_failures=True) == expected, shown
        alone = [run for run in expected if len(run[0]) < 2]
        assert runs(second_failures=False) == alone, shown
