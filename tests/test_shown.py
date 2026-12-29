"""What pytest shows of a test that fails while it looks at a run."""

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

from footfault import Failure, Patch, Result, run
from footfault._runs import _here, _place, _whose

pytest_plugins = ["pytester"]

SETTING = """
import unittest
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, run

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
    failures = [Failure(OSError), Failure(TimeoutError)]
    return run(publish, [Patch(store.put, failures=failures)], reset=[done.clear])


def whole(result):
    return done == (["a", "b"] if result else [])

"""
SECOND = "footfault: call #1 to SimpleNamespace.put('b') failing with OSError()"
ALSO = "footfault: call #1 to SimpleNamespace.put('b') failing with TimeoutError()"
THEN = [
    "footfault: call #1 was made at test_it.py:15 in publish",
    "footfault: after that: no more calls",
    "footfault: the target returned False",
]

# A test, and the notes pytest shows of it.
SHOWN = {
    "in a loop": (
        """
def test_it():
    for result in runs():
        assert whole(result.return_value)
""",
        [SECOND, *THEN],
    ),
    "with the run as the message": (
        """
def test_it():
    for result in runs():
        assert whole(result.return_value), result
""",
        THEN,
    ),
    "with the run first in the message": (
        """
def test_it():
    for result in runs():
        assert whole(result.return_value), (result, done)
""",
        THEN,
    ),
    "with none failing": (
        """
def test_it():
    taken = runs()
    happy = next(taken)
    assert not whole(happy.return_value)
""",
        ["footfault: no call failing", "footfault: the target returned True"],
    ),
    "another error": (
        """
def test_it():
    for result in runs():
        {True: 1}[whole(result.return_value)]
""",
        [SECOND, *THEN],
    ),
    "after leaving the loop": (
        """
def test_it():
    for result in runs():
        if not whole(result.return_value):
            break
    assert done == []
""",
        [SECOND, *THEN],
    ),
    "subtests": (
        """
def test_it(subtests):
    for result in runs():
        with subtests.test():
            assert whole(result.return_value)
""",
        [SECOND, *THEN, ALSO, *THEN],
    ),
    "unittest": (
        """
class TestIt(unittest.TestCase):
    def test_it(self):
        for result in runs():
            self.assertTrue(whole(result.return_value))
""",
        [SECOND, *THEN],
    ),
    "an error that cannot say what it is": (
        """
class Broken(Exception):
    def __str__(self):
        raise ValueError


def test_it():
    for result in runs():
        if not whole(result.return_value):
            raise Broken
""",
        [SECOND, *THEN],
    ),
    "from a directory that is gone": (
        """
def test_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tmp_path.rmdir()
    for result in runs():
        assert whole(result.return_value)
""",
        [SECOND, *THEN],
    ),
    "after every run": (
        """
def test_it():
    for result in runs():
        pass
    assert done == []
""",
        [],
    ),
    "an error of a run, which names it itself": (
        """
def test_it():
    failures = [Failure(KeyError)]
    for result in run(publish, [Patch(store.put, failures=failures)]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put('a') failing with KeyError()",
            "footfault: call #0 was made at test_it.py:14 in publish",
            "footfault: after that: no more calls",
            "footfault: where raising this is right, say so with `result.raised`",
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

    for result in run(refusing, [Patch(store.put, failures=[Failure(OSError)])]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put('a') failing with OSError()",
            "footfault: call #0 was made at test_it.py:33 in refusing",
            "footfault: after that: no more calls",
        ],
    ),
    "a run in a directory that is gone": (
        """
def test_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tmp_path.rmdir()
    failures = [Failure(KeyError)]
    for result in run(publish, [Patch(store.put, failures=failures)]):
        pass
""",
        [
            "footfault: call #0 to SimpleNamespace.put('a') failing with KeyError()",
            "footfault: call #0 was made at {here}/test_it.py:14 in publish",
            "footfault: after that: no more calls",
            "footfault: where raising this is right, say so with `result.raised`",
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
def test_a_failing_test_shows_the_run_it_looks_at(kind: str, pytester: pytest.Pytester):
    test, notes = SHOWN[kind]
    pytester.makepyfile(test_it=SETTING + test)

    shown = pytester.runpytest_inprocess()

    assert shown.ret == pytest.ExitCode.TESTS_FAILED
    assert re.findall(r"^E +(footfault: .*)$", shown.stdout.str(), re.MULTILINE) == (
        [note.format(here=pytester.path) for note in notes]
    )


def tried(pytester: pytest.Pytester, *options: str) -> list[str]:
    shown = pytester.runpytest_inprocess(*options)
    return [line for line in shown.stdout.lines if ", failing " in line]


def test_what_passing_tests_tried_is_listed_when_pytest_is_verbose(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_it=SETTING
        + """

def undone(*names):
    return [
        Patch(store.put, failures=[Failure(OSError), Failure(TimeoutError)]),
        Patch(store.undo, failures=[Failure(OSError)]),
        Patch(store.log),
    ]


store.undo, store.log = lambda: None, lambda: None


def target():
    try:
        store.put("a")
    except OSError:
        try:
            store.undo()
        except OSError:
            pass


def test_nothing_looked_at():
    assert not run.__doc__.startswith("x")


def test_tried():
    for result in run(target, undone()):
        pass


def test_twice():
    for _ in range(2):
        for result in run(target, undone()):
            pass


def test_only_answered():
    list(run(target, [Patch(store.put)]))


def test_failing():
    for result in runs():
        assert whole(result.return_value)
"""
    )

    assert tried(pytester, "-v") == [
        (
            "test_it.py::test_tried: 5 runs, failing"
            " SimpleNamespace.put x4, SimpleNamespace.undo x2"
        ),
        (
            "test_it.py::test_twice: 10 runs, failing"
            " SimpleNamespace.put x8, SimpleNamespace.undo x4"
        ),
        "test_it.py::test_only_answered: 1 run, failing nothing",
    ]
    assert tried(pytester) == []


def test_a_call_let_through_after_many_tries_is_listed_when_pytest_is_verbose(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_it=SETTING
        + """

@pytest.mark.parametrize("tries", [100, 101])
def test_tried(tries):
    def target():
        for _ in range(tries):
            try:
                return store.put("a")
            except OSError:
                pass

    list(run(target, [Patch(store.put, failures=[Failure(OSError)])]))
"""
    )

    shown = pytester.runpytest_inprocess("-v").stdout.lines
    line = next(at for at, line in enumerate(shown) if "[101]: " in line)
    told = [line for line in shown if "let through" in line]

    assert len(told) == 1
    assert shown[line + 1] == told[0]
    assert re.fullmatch(
        r"    let through after failing 100 tries: SimpleNamespace\.put at"
        r" test_it\.py:\d+ in target",
        told[0],
    )


def test_the_assertions_a_passing_test_checked_are_listed_when_pytest_is_more_verbose(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_it=SETTING
        + """
from footfault import check


def a_failed_publish_says_so(result):
    assert result.return_value is False


def a_second_put_that_timed_out_says_so(result):
    if result.calls()[0].failure is None and any("TimeoutError" in str(each) for each in result.failures()):
        assert result.return_value is False


def every_publish_ends(result):
    assert result.return_value in (True, False)


def test_checked():
    each = runs()
    next(each)
    check(each, a_failed_publish_says_so, a_second_put_that_timed_out_says_so)
    check(runs(), every_publish_ends)


def test_looped():
    for result in runs():
        pass
"""
    )

    def listed(*options: str) -> list[str]:
        shown = pytester.runpytest_inprocess(*options).stdout.lines
        start = next(i for i, line in enumerate(shown) if "= footfault =" in line)
        return [line for line in shown[start + 1 :] if line and "passed in" not in line]

    checked = "test_it.py::test_checked: 10 runs, failing SimpleNamespace.put x8"
    looped = "test_it.py::test_looped: 5 runs, failing SimpleNamespace.put x4"
    assert listed("-vv") == [
        checked,
        "    checked on 4 runs: a failed publish says so",
        "    checked on 1 run: a second put that timed out says so",
        "    checked on 5 runs: every publish ends",
        looped,
    ]
    assert listed("-v") == [checked, looped]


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

from footfault import Failure, Patch, run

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
    for result in run(hanging, [Patch(store.put, failures=[Failure(OSError)])]):
        pass
"""
    )

    shown = pytester.runpytest_subprocess(timeout=20)

    assert shown.ret == pytest.ExitCode.INTERRUPTED
    shown.stdout.fnmatch_lines(
        [
            "footfault: call #0 to SimpleNamespace.put() failing with OSError()",
            "footfault: call #0 was made at test_it.py:17 in hanging",
            "footfault: after that: no more calls*",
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


def failing(target: Callable[[SimpleNamespace], object]) -> Result[object]:
    api = SimpleNamespace(get=lambda: "real", get_async=got)
    patches = [
        Patch(getattr(api, name), failures=[Failure(OSError)])
        for name in ("get", "get_async")
    ]
    _, result = run(lambda: target(api), patches)
    return result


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

    _, *failed = run(
        target,
        [Patch(getattr(owner, name), failures=[Failure(OSError)])],
    )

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


def test_the_folder_the_test_is_in_is_told_unless_it_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    gone = [Failure(FileNotFoundError("gone")), Failure(PermissionError("not yours"))]
    for result in run(_here, [Patch(Path.cwd, failures=gone)]):
        assert result.raised is None
        assert result.return_value == (None if result.failures() else tmp_path)
