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
import re
import sys
import weakref
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Collection,
    Mapping,
    Sequence,
)
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Literal, ParamSpec, TypeVar

import pytest

from footfault import Call, Failure, NoCallToFailError, Patch, Result, run

_P = ParamSpec("_P")
_T = TypeVar("_T")

PROGRAMS = range(int(os.environ.get("FOOTFAULT_PROGRAMS", "400")))


def step_of(call: Call) -> int | None:
    """Which step of a stream a call is, as its text says."""
    said = re.search(r" step (\d+)$", str(call))
    return None if said is None else int(said[1])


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
        self.fails_at: Collection[int] = ()
        self.real = self.body(style, "real", counts=True)
        # What an instance is given in its place is a call to the patch of
        # its class only where the class decides what is kept.
        self.other = self.body(style, "other", counts=kind in DATA)
        self.owners = self.held_by_classes()
        self.reset()

    def body(self, style: str, label: str, *, counts: bool) -> Callable[..., object]:
        def said(args: tuple[object, ...]) -> object:
            if counts:
                self.made += 1
                if self.made - 1 in self.fails_at:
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

    def call_of(self, name: str) -> Callable[..., object]:
        """The call as a test gives it: where a class makes one each time it is
        asked, what makes them."""
        owner = self.owners[name]
        if self.kind == "partialmethod" or self.kind in DATA:
            return vars(owner)[READ]
        return get(owner)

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
    """Sets of owners with a patch, in every order. The topmost class is in
    each, so that every call that counts is one to a patch. The others are
    those whose call is another than that of the topmost class."""
    others = {
        "function": INSTANCES,
        "classmethod": ("Middle",),
        "metaclass": ("Middle",),
    }.get(kind, ())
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
        shown = f"program {number}: {kind}, {style}, patches on {owners}, {program}"

        def by_hand(
            *fails_at: int,
            world: World = world,
            program: Sequence[tuple[str, str]] = program,
        ) -> tuple[object, int, dict[str, list[object]]]:
            world.reset()
            world.fails_at = fails_at
            gave = world.target(program)()
            world.fails_at = ()
            return gave, world.made, world.state()

        at_first = world.state()
        happy = by_hand()
        alone = [happy, *map(by_hand, range(happy[1]))]
        world.reset()
        patches = [
            Patch(world.call_of(name), failures=[Failure(Refused)]) for name in owners
        ]
        runs = run(world.target(program), patches, reset=[world.reset])
        if not happy[1]:
            with pytest.raises(NoCallToFailError):
                next(runs)
            continue

        def compare(
            result: Result[object],
            left: dict[str, list[object]],
            expected: tuple[object, int, dict[str, list[object]]],
            at_first: dict[str, list[object]] = at_first,
            shown: str = shown,
            program: Sequence[tuple[str, str]] = program,
            owners: Sequence[str] = owners,
        ) -> None:
            gave, made, state = expected
            assert result.return_value == gave, (shown, result)
            assert len(result.calls()) == made, (shown, result)
            # What code took from one and gave to another stays there.
            if all(does != "share" for does, _ in program):
                # An instance with a patch is as it was before the run.
                changed = state | {
                    name: at_first[name] for name in owners if name in INSTANCES
                }
                assert left == changed, (shown, result)

        for expected in alone:
            result = next(runs)
            compare(result, world.state(), expected)
        # What is left are the runs that fail every call to a patch.
        for result in runs:
            of = result.failed_calls()[0]
            failed = [
                at for at, call in enumerate(result.calls()) if call.failure is not None
            ]
            assert failed == [
                at
                for at, call in enumerate(result.calls())
                if (call.function, step_of(call)) == (of.function, step_of(of))
            ], (shown, result)
            assert len(failed) > 1, (shown, result)
            compare(result, world.state(), by_hand(*failed))


# What code does with calls of every style, and the ways they fail: each run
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


def fails(failure: Failure) -> object:
    """What comes of a call that fails so, written by hand."""
    if failure.effect is Refused:
        raise Refused
    return failure.effect


FAILURES = [
    Failure(Refused),
    Failure("bad", label="bad"),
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

    def __init__(self, log: list[str], plan: Mapping[int, Failure]) -> None:
        self.answers = answers(log)
        self.plan = plan
        self.made: list[Met] = []

    def meets(self, name: str, step: int | None = None) -> Failure | None:
        met = self.plan.get(len(self.made))
        self.made.append((name, step, met))
        return met

    def call(self, name: str) -> object:
        failure = self.meets(name)
        if failure is None:
            return self.answers[name]()
        return fails(failure)

    async def call_async(self, name: str) -> object:
        failure = self.meets(name)
        if failure is None:
            return await used(self.answers[name])
        return fails(failure)

    async def stream(self, name: str) -> AsyncGenerator[object, None]:
        answer = self.answers[name]()
        assert isinstance(answer, AsyncGenerator)
        async with contextlib.aclosing(answer):
            for step in itertools.count():
                failure = self.meets(name, step)
                item = await anext(answer, None)
                if failure is not None:
                    yield fails(failure)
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
    """Does what is handed to a thread at once, as `run` does."""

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

Outcome = tuple[list[str], list[Met]]


def by_hand(program: Sequence[Step], plan: Mapping[int, Failure]) -> Outcome:
    log: list[str] = []
    hand = ByHand(log, plan)

    async def run() -> None:
        asyncio.get_running_loop().set_default_executor(AtOnce())
        await run_all(program, hand.calls().__getitem__, log)

    asyncio.run(run())
    return log, hand.made


def test_every_run_is_the_run_with_its_failures_put_in_by_hand():
    failing_more = 0
    for number in PROGRAMS:
        choices = Choices(number)
        failures = {
            name: [choices.of(FAILURES)] if choices.of((True, False)) else []
            for name in CALLS
        }
        program = program_of(choices)
        happy = by_hand(program, {})
        if not any(failures[name] for name, _, _ in happy[1]):
            continue
        log: list[str] = []
        service = Service()
        answer = answers(log)
        patches = [
            Patch(getattr(service, name), fake=answer[name], failures=failures[name])
            for name in CALLS
        ]

        async def target(
            program: Sequence[Step] = program,
            service: Service = service,
            log: list[str] = log,
        ) -> list[str]:
            await run_all(program, functools.partial(getattr, service), log)
            return list(log)

        runs = [
            (
                result.return_value,
                [
                    (
                        str(call).partition(".")[2].partition("(")[0],
                        step_of(call),
                        call.failure,
                    )
                    for call in result.calls()
                ],
            )
            for result in run(target, patches, reset=[log.clear])
        ]

        shown = f"program {number}: {program}, {failures}"
        # Every call fails alone in every way first.
        alone = [
            by_hand(program, {at: failure})
            for at, (name, _, _) in enumerate(happy[1])
            for failure in failures[name]
        ]
        assert runs[: 1 + len(alone)] == [happy, *alone], shown
        plans = [
            {at: failure for at, (_, _, failure) in enumerate(made) if failure}
            for _, made in runs
        ]
        for result, plan in zip(runs, plans, strict=True):
            assert result == by_hand(program, plan), shown
        assert all(len(plan) > 1 for plan in plans[1 + len(alone) :]), shown
        assert len({tuple(plan.items()) for plan in plans}) == len(plans), shown
        failing_more += len(plans) - 1 - len(alone)
    assert failing_more


@dataclass(frozen=True)
class Attempt:
    """A call that is made up to `times` times. When it fails each time, the
    code makes the calls in `recover`, then leaves out the next `skips`."""

    name: str
    times: int
    recover: Sequence[str]
    skips: int


# A call by its name, and whether a failure brought it about.
How = Literal["", "retrying", "recovering"]


def attempts_of(choices: Choices) -> list[Attempt]:
    return [
        Attempt(
            choices.of(RECOVERED),
            choices.of((1, 1, 2)),
            [choices.of(RECOVERED) for _ in range(choices.of((0, 1, 2)))],
            choices.of((0, 0, 1, 2)),
        )
        for _ in range(choices.of((1, 2, 3, 4)))
    ]


RECOVERED = ("fetch", "store", "notify")


def attempted(
    program: Sequence[Attempt],
    call: Callable[[int, str, How], None],
) -> None:
    skips = 0
    for at, step in enumerate(program):
        if skips:
            skips -= 1
            continue
        for time in range(step.times):
            try:
                call(at, step.name, "retrying" if time else "")
            except Refused:
                continue
            break
        else:
            for name in step.recover:
                with contextlib.suppress(Refused):
                    call(at, name, "recovering")
            skips = step.skips


def noted(
    made: list[tuple[int, How]], service: object, step: int, name: str, how: How
) -> None:
    made.append((step, how))
    getattr(service, name)()


def test_what_code_does_about_a_failure_fails_somewhere():
    """Whatever the code does only once something has failed is failed in some run,
    and each call it tries again fails, in some run, on every try."""
    for number in PROGRAMS:
        choices = Choices(number)
        program = attempts_of(choices)
        service = SimpleNamespace(**{name: lambda _=name: None for name in RECOVERED})
        patches = [
            Patch(getattr(service, name), failures=[Failure(Refused)])
            for name in RECOVERED
        ]

        def target(
            program: Sequence[Attempt] = program, service: object = service
        ) -> list[tuple[int, How]]:
            made: list[tuple[int, How]] = []
            attempted(program, functools.partial(noted, made, service))
            return made

        runs = list(run(target, patches))

        shown = f"program {number}: {program}"
        made: set[How] = set()
        failed: set[How] = set()
        for result in runs:
            for (_, how), call in zip(result.return_value, result.calls(), strict=True):
                made.add(how)
                if call.failure is not None:
                    failed.add(how)
        assert made == failed, shown
        for step, attempt in enumerate(program):
            tries = [
                [
                    call.failure is not None
                    for (at, how), call in zip(
                        result.return_value, result.calls(), strict=True
                    )
                    if at == step and how != "recovering"
                ]
                for result in runs
            ]
            assert [True] * attempt.times in tries, (shown, step)


class Jobs:
    """What each of some tasks asks of a service, taking turns at each call."""

    async def ask(self, job: int, step: int, how: str) -> None:
        await asyncio.sleep(0)


async def job(service: Jobs, number: int, steps: Sequence[tuple[int, bool]]) -> None:
    for step, (times, tells) in enumerate(steps):
        for time in range(times):
            try:
                await service.ask(number, step, "retrying" if time else "")
            except Refused:
                continue
            break
        else:
            if tells:
                with contextlib.suppress(Refused):
                    await service.ask(number, step, "telling")


JOBS = [
    steps
    for size in (1, 2)
    for steps in itertools.product(
        itertools.product((1, 2), (False, True)), repeat=size
    )
]


@pytest.mark.parametrize("first", JOBS)
def test_what_the_task_that_met_a_failure_does_about_it_is_failed_too(
    first: Sequence[tuple[int, bool]],
):
    """Whatever turns the tasks take, which a failure changes."""
    service = Jobs()
    fails = Failure(Refused)
    for second in JOBS:

        async def target(second: Sequence[tuple[int, bool]] = second) -> None:
            await asyncio.gather(job(service, 0, first), job(service, 1, second))

        failed = [
            [call.args for call in result.failed_calls()]
            for result in run(target, [Patch(service.ask, failures=[fails])])
            # One in which every call fails, whatever led to it.
            if not result.failed_calls()
            or len(result.failed_calls()) < len(result.calls())
        ]

        # What another task does is never taken for what the failure led to.
        assert all(len({args[:2] for args in result}) <= 1 for result in failed), second
        for number, steps in enumerate((first, second)):
            for step, (times, _) in enumerate(steps):
                tries = [(number, step, how) for how in ("", "retrying")[:times]]
                assert tries in failed, second
        tells = any(tells for _, tells in (*first, *second))
        told = any(args[2] == "telling" for result in failed for args in result)
        assert told == tells, second


@pytest.mark.parametrize("sent", [0, 1, 2])
def test_what_other_tasks_do_about_a_failure_is_failed_too(sent: int):
    """A task that reports what others met makes its reports from the line it
    makes its other ones from."""
    service = SimpleNamespace(fetch=lambda: None, report=lambda text: None)

    async def target() -> None:
        reports: asyncio.Queue[str | None] = asyncio.Queue()

        async def fetching() -> None:
            for _ in range(2):
                try:
                    service.fetch()
                except Refused:
                    await reports.put("failed")
                    await reports.put("retrying")
            for _ in range(sent):
                await reports.put("done")
            await reports.put(None)

        async def reporting() -> None:
            while (text := await reports.get()) is not None:
                with contextlib.suppress(Refused):
                    service.report(text)

        await asyncio.gather(fetching(), reporting())

    patches = [
        Patch(getattr(service, name), failures=[Failure(Refused)])
        for name in ("fetch", "report")
    ]

    met = [
        (result.failed_calls()[0] is result.calls()[0], result.failed_calls()[1].args)
        for result in run(target, patches)
        if result.failed_calls(to=service.fetch)
        and result.failed_calls(to=service.report)
    ]

    assert [args for _, args in met] == [("failed",), ("retrying",)] * 2
    assert [first for first, _ in met] == [True, True, False, False]


def left_over(expected: Sequence[str], after: Sequence[str]) -> list[int]:
    """The positions in `after` not matched, with every way to match tried: the
    most that can be are, and of those ways, the one that matches the latest."""

    def picked(calls: Sequence[str], at: tuple[int, ...]) -> tuple[str, ...]:
        return tuple(calls[position] for position in at)

    for size in range(min(len(expected), len(after)), 0, -1):
        found = {
            picked(expected, at)
            for at in itertools.combinations(range(len(expected)), size)
        }
        matches = [
            at
            for at in itertools.combinations(range(len(after)), size)
            if picked(after, at) in found
        ]
        if matches:
            latest = max(matches, key=lambda at: at[::-1])
            return [at for at in range(len(after)) if at not in latest]
    return list(range(len(after)))


ORDERS = [order for size in range(5) for order in itertools.product("ab", repeat=size)]


@pytest.mark.parametrize("expected", ORDERS, ids="".join)
def test_each_call_left_over_is_failed_too(expected: Sequence[str]):
    service = SimpleNamespace(first=lambda: None, a=lambda: None, b=lambda: None)
    patches = [
        Patch(getattr(service, name), failures=[Failure(Refused)])
        for name in ("first", "a", "b")
    ]
    for after in ORDERS:

        def target(after: Sequence[str] = after) -> None:
            calls = expected
            try:
                service.first()
            except Refused:
                calls = after
            for name in calls:
                with contextlib.suppress(Refused):
                    getattr(service, name)()

        failed = [
            [at for at, call in enumerate(result.calls()) if call.failure is not None]
            for result in run(target, patches)
            if result.failed_calls()[:1] == result.calls()[:1]
        ]

        assert failed == [
            [0],
            *([0, at + 1] for at in left_over(expected, after)),
        ], after
