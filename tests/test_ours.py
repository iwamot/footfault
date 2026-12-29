"""Footfault goes on working where a patch is a function it uses itself."""

from __future__ import annotations

import asyncio
import builtins
import inspect
import itertools
import os
import posixpath
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import BuiltinFunctionType, FunctionType, ModuleType

import pytest

from footfault import Failure, Patch, run
from footfault._ours import OURS, THEIRS, WORKING, ours


class Refused(Exception):
    pass


def functions(module: ModuleType, *without: str) -> list[Callable[..., object]]:
    """The functions a module gives, but for those that look at their caller."""
    return [
        held
        for name, held in vars(module).items()
        if isinstance(held, BuiltinFunctionType | FunctionType)
        and not name.startswith("_")
        and name not in without
    ]


# Some modules give a function of another too.
USED = list(
    dict.fromkeys(
        [
            *functions(builtins, "breakpoint", "eval", "exec", "exit", "quit"),
            *functions(os, "abort", "fork", "forkpty"),
            *functions(posixpath),
            *functions(inspect, "currentframe", "stack"),
            *functions(threading),
            *functions(time),
        ]
    )
)


@pytest.mark.parametrize("kind", ["function", "generator", "async", "async stream"])
def test_a_function_footfault_uses_can_be_patched(kind: str):
    """They are replaced beside a call of the given kind, which has to be recorded
    and failed as it is without those patches."""

    class Api:
        def function(self) -> str:
            return "real"

        def generator(self) -> Iterator[str]:
            yield "real"

        async def coroutine(self) -> str:
            return "real"

        async def stream(self) -> AsyncIterator[str]:
            yield "real"

    api = Api()

    async def awaited() -> str:
        return await api.coroutine()

    async def streamed() -> str:
        async for item in api.stream():
            return item
        return "nothing"

    def used() -> str:
        match kind:
            case "function":
                return api.function()
            case "generator":
                for item in api.generator():
                    return item
                return "nothing"
            case "async":
                return asyncio.run(awaited())
            case _:
                return asyncio.run(streamed())

    def target() -> str:
        try:
            return used()
        except Refused:
            return "refused"

    call = {
        "function": api.function,
        "generator": api.generator,
        "async": api.coroutine,
        "async stream": api.stream,
    }[kind]
    refused = Patch(call, failures=[Failure(Refused)])

    # asyncio keeps the types it has seen, so its first run makes more calls.
    assert target() == "real"
    # A few at a time, as finding what holds them takes the most.
    for some in itertools.batched(USED, 40):
        runs = list(run(target, [*map(Patch, some), refused]))

        assert [result.return_value for result in runs] == ["real", "refused"], some
        assert [len(result.calls(to=refused)) for result in runs] == [1, 1], some


def test_a_function_footfault_uses_fails_only_where_the_code_calls_it():
    def target() -> int | str:
        try:
            return len("abc")
        except Refused:
            return "refused"

    runs = list(run(target, [Patch(len, failures=[Failure(Refused)])]))

    assert [result.return_value for result in runs] == [3, "refused"]
    assert [len(result.calls()) for result in runs] == [1, 1]


FOLLOWED = """
from footfault import Failure, Patch, run

import followed

patch = Patch(len, failures=[Failure(OSError)])
runs = list(run(followed.target, [patch]))
print([(result.return_value, len(result.calls())) for result in runs])
"""

# Coverage looks at a file as the code first gets to it, so the run gets to one.
TARGET = """
from pathlib import Path

FIRST_SEEN = compile("SEEN = True", Path("first_seen.py").resolve(), "exec")


def target():
    exec(FIRST_SEEN, {})
    try:
        return len("abc")
    except OSError:
        return "failed"
"""


@pytest.mark.parametrize("core", ["ctrace", "pytrace", "sysmon"])
def test_what_measures_coverage_makes_no_call_of_the_code(tmp_path: Path, core: str):
    (tmp_path / "script.py").write_text(FOLLOWED)
    (tmp_path / "followed.py").write_text(TARGET)
    (tmp_path / "first_seen.py").write_text("SEEN = True")

    ran = subprocess.run(
        [sys.executable, "-m", "coverage", "run", "--source=.", "script.py"],
        check=False,
        cwd=tmp_path,
        env=os.environ | {"COVERAGE_CORE": core},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert ran.stdout == "[(3, 1), ('failed', 1)]\n", ran.stderr


def test_work_is_footfaults_own_until_it_ends_however_it_ends():
    def work(*args: object, raised: Exception | None = None) -> object:
        """Does it."""
        assert WORKING.yes
        with THEIRS:
            assert not WORKING.yes
        if raised is not None:
            raise raised
        return args

    working = ours(work)
    assert inspect.unwrap(working) is work
    assert inspect.getdoc(working) == "Does it."
    for around, before in ((THEIRS, False), (OURS, True)):
        for args in ((), (1,), (1, "a")):
            with around:
                assert working(*args) == args
                assert WORKING.yes is before
                refused = Refused()
                with pytest.raises(Refused) as raised:
                    working(*args, raised=refused)
                assert raised.value is refused
                assert WORKING.yes is before
