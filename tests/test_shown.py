"""What pytest shows of a test that fails while it looks at a case."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from footfault import Boundary, Case, cases, raises
from footfault._cases import _place, _whose

pytest_plugins = ["pytester"]

SETTING = """
import unittest
from types import SimpleNamespace

import pytest

from footfault import Boundary, cases, raises

done = []
store = SimpleNamespace(put=done.append)


def publish():
    try:
        store.put("a")
        store.put("b")
    except OSError:
        return False
    return True


def runs():
    failures = [raises(OSError), raises(TimeoutError)]
    return cases(publish, [Boundary(store, "put", failures=failures)], before=done.clear)


def whole(result):
    return done == (["a", "b"] if result else [])

"""
SECOND = "footfault: call #1 to SimpleNamespace.put failing with OSError()"
ALSO = "footfault: call #1 to SimpleNamespace.put failing with TimeoutError()"
MADE = "footfault: call #1 was made at test_it.py:15 in publish"

# A test, and the notes pytest shows of it.
SHOWN = {
    "in a loop": (
        """
def test_it():
    for case in runs():
        assert whole(case.result)
""",
        [SECOND, MADE],
    ),
    "with the case as the message": (
        """
def test_it():
    for case in runs():
        assert whole(case.result), case
""",
        [MADE],
    ),
    "with the case first in the message": (
        """
def test_it():
    for case in runs():
        assert whole(case.result), (case, done)
""",
        [MADE],
    ),
    "with none failing": (
        """
def test_it():
    taken = runs()
    happy = next(taken)
    assert not whole(happy.result)
""",
        ["footfault: no call failing"],
    ),
    "another error": (
        """
def test_it():
    for case in runs():
        {True: 1}[whole(case.result)]
""",
        [SECOND, MADE],
    ),
    "after leaving the loop": (
        """
def test_it():
    for case in runs():
        if not whole(case.result):
            break
    assert done == []
""",
        [SECOND, MADE],
    ),
    "subtests": (
        """
def test_it(subtests):
    for case in runs():
        with subtests.test():
            assert whole(case.result)
""",
        [SECOND, MADE, ALSO, MADE],
    ),
    "unittest": (
        """
class TestIt(unittest.TestCase):
    def test_it(self):
        for case in runs():
            self.assertTrue(whole(case.result))
""",
        [SECOND, MADE],
    ),
    "an error that cannot say what it is": (
        """
class Broken(Exception):
    def __str__(self):
        raise ValueError


def test_it():
    for case in runs():
        if not whole(case.result):
            raise Broken
""",
        [SECOND, MADE],
    ),
    "from a directory that is gone": (
        """
def test_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tmp_path.rmdir()
    for case in runs():
        assert whole(case.result)
""",
        [SECOND, MADE],
    ),
    "after every case": (
        """
def test_it():
    for case in runs():
        pass
    assert done == []
""",
        [],
    ),
    "an error of a run, which names it itself": (
        """
def test_it():
    failures = [raises(KeyError)]
    for case in cases(publish, [Boundary(store, "put", failures=failures)]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put failing with KeyError()",
            "footfault: call #0 was made at test_it.py:14 in publish",
        ],
    ),
    "a test's own failure in a run": (
        """
def test_it():
    def refusing():
        try:
            store.put("a")
        except OSError:
            pytest.fail("refused")

    for case in cases(refusing, [Boundary(store, "put", failures=[raises(OSError)])]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put failing with OSError()",
            "footfault: call #0 was made at test_it.py:33 in refusing",
        ],
    ),
    "a run in a directory that is gone": (
        """
def test_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tmp_path.rmdir()
    failures = [raises(KeyError)]
    for case in cases(publish, [Boundary(store, "put", failures=failures)]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put failing with KeyError()",
            "footfault: call #0 was made at {here}/test_it.py:14 in publish",
        ],
    ),
    "a later test": (
        """
kept = runs()


def test_first():
    next(kept)


def test_it():
    assert done == []
""",
        [],
    ),
}


@pytest.mark.parametrize("kind", SHOWN)
def test_a_failing_test_shows_the_case_it_looks_at(
    kind: str, pytester: pytest.Pytester
):
    test, notes = SHOWN[kind]
    pytester.makepyfile(test_it=SETTING + test)

    shown = pytester.runpytest_inprocess()

    assert shown.ret == pytest.ExitCode.TESTS_FAILED
    assert re.findall(r"^E +(footfault: .*)$", shown.stdout.str(), re.MULTILINE) == (
        [note.format(here=pytester.path) for note in notes]
    )


@pytest.mark.parametrize("waiting", ["signal.pause()", "asyncio.run(forever())"])
def test_a_run_that_hangs_is_named_when_it_is_interrupted(
    waiting: str, pytester: pytest.Pytester
):
    pytester.makepyfile(
        test_it=f"""
import asyncio
import os
import signal
from types import SimpleNamespace

from footfault import Boundary, cases, raises

store = SimpleNamespace(put=lambda: None)


async def forever():
    await asyncio.Event().wait()


def hanging():
    try:
        store.put()
    except OSError:
        signal.signal(signal.SIGALRM, lambda *_: os.kill(os.getpid(), signal.SIGINT))
        signal.setitimer(signal.ITIMER_REAL, 0.2)
        {waiting}


def test_it():
    # A shell that runs the tests in the background has Ctrl-C ignored.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    for case in cases(hanging, [Boundary(store, "put", failures=[raises(OSError)])]):
        pass
"""
    )

    shown = pytester.runpytest_subprocess(timeout=20)

    assert shown.ret == pytest.ExitCode.INTERRUPTED
    shown.stdout.fnmatch_lines(
        [
            "footfault: call #0 to SimpleNamespace.put failing with OSError()",
            "footfault: call #0 was made at test_it.py:17 in hanging*",
        ]
    )


def test_a_run_of_pytest_without_footfault_does_not_import_it(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_it="""
import sys


def test_it():
    assert "_footfault_pytest" in sys.modules
    assert "footfault" not in sys.modules
"""
    )

    assert pytester.runpytest_subprocess().ret == pytest.ExitCode.OK


def failing(target: Callable[[SimpleNamespace], object]) -> Case[object]:
    api = SimpleNamespace(get=lambda: "real", get_async=got)
    boundaries = [
        Boundary(api, name, failures=[raises(OSError)]) for name in ("get", "get_async")
    ]
    _, run = cases(lambda: target(api), boundaries)
    return run


async def got() -> str:
    return "real"


def in_a_pool(api: SimpleNamespace) -> object:
    with ThreadPoolExecutor() as pool:
        return pool.submit(api.get).exception()


def through_a_library(api: SimpleNamespace) -> object:
    # pytest calls it, and in the run with none failing says it raised nothing.
    with ThreadPoolExecutor() as pool:
        return pool.submit(pytest.raises, OSError, api.get).exception()


async def in_a_task(api: SimpleNamespace) -> object:
    return await asyncio.gather(api.get_async(), return_exceptions=True)


@pytest.mark.parametrize(
    ("target", "place"),
    [
        (in_a_pool, None),
        (in_a_task, None),
        (through_a_library, "raises"),
    ],
)
def test_a_call_is_placed_in_the_code_that_leads_to_it(
    target: Callable[[SimpleNamespace], object], place: str | None
):
    (lines,) = failing(target)._led_to.values()
    found = _place(lines, Path.cwd())

    assert (found and found.split(" in ")[1]) == place


@pytest.mark.parametrize(
    ("owner", "name"),
    [(os, "getcwd"), (os, "lstat"), (os.path, "realpath"), (Path, "cwd")],
)
def test_what_finding_a_place_takes_can_itself_be_failed(owner: object, name: str):
    def target() -> str:
        try:
            Path.cwd()
            os.path.realpath(__file__)
        except OSError:
            return "failed"
        return "whole"

    _, *failed = cases(target, [Boundary(owner, name, failures=[raises(OSError)])])

    assert failed
    (lines,) = failed[0]._led_to.values()
    place = _place(lines, Path(__file__).parent)
    assert place is not None
    assert re.fullmatch(r"test_shown.py:\d+ in target", place)


def test_a_file_is_told_from_those_of_python_and_of_libraries(tmp_path: Path):
    files = [__file__, str(tmp_path / "app.py"), pytest.__file__, json.__file__]

    assert [_whose(file) for file in [*files, "<string>"]] == [
        "code",
        "code",
        "library",
        "python",
        "python",
    ]
