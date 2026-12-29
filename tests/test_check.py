"""Assertions checked on every run by `check`, and what it tells of them."""

from __future__ import annotations

import functools
import inspect
import logging
import re
import runpy
import sys
import unittest
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from _pytest._io.saferepr import saferepr

from footfault import Failure, Patch, Result, check, run
from footfault._check import (
    _broken,
    _Checked,
    _either,
    _message,
    _next_run,
    _report,
    _runs,
    _without,
)

pytest_plugins = ["pytester"]

log = logging.getLogger(__name__)


class Store:
    """A fake that keeps what it is given."""

    def __init__(self) -> None:
        self.objects: list[str] = []

    def put(self, name: str) -> None:
        self.objects.append(name)


def save(store: Store) -> str:
    """Put two objects, and say whether both are there."""
    try:
        store.put("a")
        store.put("b")
    except OSError:
        return "failed"
    return "saved"


def given_a_result(result: Result[str]) -> None:
    assert result.return_value


def runs_of(store: Store) -> Iterator[Result[str]]:
    return run(
        lambda: save(store),
        [Patch(store.put, failures=[Failure(OSError)])],
        reset=[store],
    )


def test_each_assertion_is_called_after_each_run_in_the_order_given():
    store = Store()
    seen: list[tuple[str, str, list[str]]] = []

    def first(result: Result[str]) -> None:
        seen.append(("first", str(result.return_value), list(store.objects)))
        assert result.return_value

    def second(result: Result[str]) -> None:
        seen.append(("second", str(result.return_value), list(store.objects)))
        assert result.return_value

    check(runs_of(store), first, second)

    assert seen == [
        ("first", "saved", ["a", "b"]),
        ("second", "saved", ["a", "b"]),
        ("first", "failed", []),
        ("second", "failed", []),
        ("first", "failed", ["a"]),
        ("second", "failed", ["a"]),
    ]


def test_check_returns_how_many_runs_it_was_given():
    store = Store()

    def only_about_saving(result: Result[str]) -> None:
        if result.return_value == "saved":
            assert store.objects

    runs = runs_of(store)

    assert check(runs_of(store), only_about_saving) == 3
    assert next(runs).return_value == "saved"
    assert check(runs, given_a_result) == 2


def test_a_broken_assertion_is_told_by_name_with_the_first_run_that_broke_it():
    store = Store()

    def a_result_is_given(result: Result[str]) -> None:
        assert result.return_value

    def nothing_is_left_unless_saved(result: Result[str]) -> None:
        assert result.return_value == "saved" or not store.objects, "left behind"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), a_result_is_given, nothing_is_left_unless_saved)

    lines = str(told.value).splitlines()
    assert lines[:3] == [
        "1 broken, of 2 assertions: nothing is left unless saved",
        "ok: a result is given, in 3 runs",
        "broken: nothing is left unless saved, in 1 of 3 runs, the first:",
    ]
    assert lines[3] == "    call #1 to Store.put('b') failing with OSError()"
    assert lines[4].startswith("    call #1 was made at tests/test_check.py:")
    assert lines[5].startswith("        from tests/test_check.py:")
    assert lines[6:8] == [
        "    after that: no more calls",
        "    the target returned 'failed'",
    ]
    assert re.fullmatch(
        r"    broken at tests/test_check\.py:\d+:"
        r' assert result\.return_value == "saved" or not store\.objects, "left behind"',
        lines[8],
    )
    assert lines[9].startswith("    left behind")


def shown_of_the_run(told: pytest.ExceptionInfo[AssertionError]) -> list[str]:
    """The lines on which pytest explains a value an assertion read."""
    return [line.strip() for line in str(told.value).splitlines() if "where" in line]


def test_the_run_is_told_once_and_not_again_where_pytest_shows_the_run():
    store = Store()

    def every_save_is_whole(result: Result[str]) -> None:
        assert result.return_value != "failed", f"broken by {result}"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), every_save_is_whole)

    result = "call #0 to Store.put('a') failing with OSError()"
    assert shown_of_the_run(told) == ["+  where 'failed' = result.return_value"]
    # What the assertion itself says of the run is its own to say.
    assert [
        line.strip() for line in str(told.value).splitlines() if result in line
    ] == [
        result,
        f"broken by {result}",
    ]


def test_a_run_too_long_for_pytest_to_show_whole_is_not_told_again_either():
    store = Store()
    long = Failure(OSError("disk full " * 40))

    def every_save_is_whole(result: Result[str]) -> None:
        assert result.return_value != "failed"

    with pytest.raises(AssertionError) as told:
        check(
            run(lambda: save(store), [Patch(store.put, failures=[long])]),
            every_save_is_whole,
        )

    assert len(str(told.value).splitlines()[2].strip()) > 240
    assert shown_of_the_run(told) == ["+  where 'failed' = result.return_value"]


def logging_save(store: Store, lines: int = 1) -> str:
    """Save, and log each failure."""
    try:
        store.put("a")
        store.put("b")
    except OSError:
        for line in range(lines):
            log.warning("could not save, with %d put (%d)", len(store.objects), line)
        log.exception("gave up\nfor now")
        return "failed"
    return "saved"


def logging_runs_of(store: Store, lines: int = 1) -> Iterator[Result[str]]:
    return run(
        lambda: logging_save(store, lines),
        [
            Patch(
                store.put,
                failures=[Failure(OSError("disk full"))],
            )
        ],
        reset=[store],
    )


def test_a_broken_assertion_is_told_with_what_its_first_run_logged():
    store = Store()

    def nothing_is_left_half_saved(result: Result[str]) -> None:
        assert len(store.objects) != 1

    with pytest.raises(AssertionError) as told:
        check(logging_runs_of(store), nothing_is_left_half_saved)

    # The run that failed the first put logged too, and is not the one told.
    lines = str(told.value).splitlines()
    at = lines.index("    the run logged:")
    assert lines[at + 1 : at + 5] == [
        "        WARNING test_check: could not save, with 1 put (0)",
        "        ERROR test_check: gave up",
        "        for now",
        "        OSError: disk full",
    ]
    assert lines[at + 5].startswith("    broken at ")


def test_a_run_that_logged_nothing_is_told_without_a_log():
    store = Store()

    def one_put_never_fails(result: Result[str]) -> None:
        assert result.return_value == "saved"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), one_put_never_fails)

    assert "logged" not in str(told.value)


def test_a_long_log_is_told_by_its_last_lines():
    store = Store()

    def nothing_is_left_half_saved(result: Result[str]) -> None:
        assert len(store.objects) != 1

    with pytest.raises(AssertionError) as told:
        check(logging_runs_of(store, lines=30), nothing_is_left_half_saved)

    lines = str(told.value).splitlines()
    at = lines.index("    the run logged:")
    assert lines[at + 1] == "        (13 lines before these)"
    assert lines[at + 2].endswith("could not save, with 1 put (13)")
    assert lines[at + 21] == "        OSError: disk full"
    assert lines[at + 22].startswith("    broken at ")


def test_check_leaves_the_logging_as_it_found_it():
    store = Store()
    before = list(logging.getLogger().handlers)

    def raising(result: Result[str]) -> None:
        raise KeyError("oops")

    with pytest.raises(KeyError):
        check(logging_runs_of(store), raising)
    check(logging_runs_of(store), given_a_result)

    assert logging.getLogger().handlers == before


def test_a_broken_assertion_keeps_neither_the_others_nor_the_later_runs_from_going():
    store = Store()
    results: list[str] = []

    def never_kept(result: Result[str]) -> None:
        raise AssertionError

    def looked_at(result: Result[str]) -> None:
        results.append(result.return_value)
        assert result.return_value

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), never_kept, looked_at)

    assert results == ["saved", "failed", "failed"]
    assert "broken: never kept, in 3 of 3 runs, the first:" in str(told.value)
    assert "    no call failing" in str(told.value)


def test_an_assertion_is_checked_only_on_the_runs_it_holds_for():
    store = Store()
    checked: list[str] = []

    def a_failure_leaves_at_most_one_object(result: Result[str]) -> None:
        if result.failed_calls():
            checked.append(str(result))
            assert len(store.objects) < 2

    check(runs_of(store), a_failure_leaves_at_most_one_object)

    assert checked == [
        "call #0 to Store.put('a') failing with OSError()",
        "call #1 to Store.put('b') failing with OSError()",
    ]


def test_an_assertion_left_with_no_run_is_told_like_a_broken_one():
    store = Store()

    def kept(result: Result[str]) -> None:
        assert result.return_value

    def about_a_third_put(result: Result[str]) -> None:
        if len(result.calls()) > 2:
            assert store.objects

    def broken(result: Result[str]) -> None:
        assert result.return_value == "saved"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), kept, about_a_third_put, broken)

    lines = str(told.value).splitlines()
    assert lines[0] == (
        "1 broken and 1 not checked, of 3 assertions: broken, about a third put"
    )
    assert lines[1:4] == [
        "ok: kept, in 3 runs",
        "not checked: about a third put, as no run got to an `assert` in it",
        "broken: broken, in 2 of 3 runs, the first:",
    ]


def test_with_the_first_run_taken_the_assertions_are_checked_on_the_rest():
    store = Store()
    results: list[str] = []
    runs = runs_of(store)
    assert next(runs).return_value == "saved"

    def failed(result: Result[str]) -> None:
        results.append(result.return_value)
        assert result.return_value == "failed"

    check(runs, failed)

    assert results == ["failed", "failed"]


def test_with_no_run_left_every_assertion_is_told_as_not_checked():
    def a_single_run(result: Result[str]) -> None:
        assert result.return_value

    with pytest.raises(AssertionError) as told:
        check([], a_single_run)

    assert str(told.value).splitlines() == [
        "1 not checked, of 1 assertions: a single run",
        "not checked: a single run, as there was no run",
    ]


def test_one_run_is_counted_as_one():
    store = Store()

    def kept(result: Result[str]) -> None:
        assert result.return_value

    def broken(result: Result[str]) -> None:
        raise AssertionError("no")

    with pytest.raises(AssertionError) as told:
        check([next(runs_of(store))], kept, broken)

    assert "ok: kept, in 1 run\n" in str(told.value)
    assert "broken: broken, in 1 of 1 run, the first:" in str(told.value)


def test_an_assertion_with_no_name_of_its_own_is_told_by_what_it_is():
    store = Store()

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), lambda result: None)

    assert re.fullmatch(
        r"1 not checked, of 1 assertions: <function .*<lambda>>",
        str(told.value).splitlines()[0],
    )


def test_what_an_assertion_raises_other_than_from_an_assert_gets_out():
    store = Store()
    results: list[str] = []

    def misspelt(result: Result[str]) -> None:
        results.append(result.return_value)
        raise AttributeError("reslt")

    with pytest.raises(AttributeError, match="reslt"):
        check(runs_of(store), misspelt)

    assert results == ["saved"]


def test_pytest_fail_breaks_an_assertion_as_an_assert_does():
    store = Store()
    results: list[str] = []

    def nothing_is_left_unless_saved(result: Result[str]) -> None:
        if result.return_value != "saved" and store.objects:
            pytest.fail("left behind")

    def looked_at(result: Result[str]) -> None:
        results.append(result.return_value)
        assert result.return_value

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), nothing_is_left_unless_saved, looked_at)

    assert results == ["saved", "failed", "failed"]
    lines = str(told.value).splitlines()
    assert lines[1] == "broken: nothing is left unless saved, in 1 of 1 run, the first:"
    assert re.fullmatch(
        r'    broken at tests/test_check\.py:\d+: pytest\.fail\("left behind"\)',
        lines[-3],
    )
    assert lines[-2:] == ["    left behind", "ok: looked at, in 3 runs"]


def test_a_pytest_raises_in_which_nothing_was_raised_breaks_an_assertion():
    store = Store()

    def no_second_object_is_there(result: Result[str]) -> None:
        with pytest.raises(IndexError):
            store.objects[1]

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), no_second_object_is_there)

    lines = str(told.value).splitlines()
    assert lines[1] == "broken: no second object is there, in 1 of 3 runs, the first:"
    assert lines[2] == "    no call failing"
    assert re.fullmatch(
        r"    broken at tests/test_check\.py:\d+: with pytest\.raises\(IndexError\):",
        lines[-2],
    )
    assert lines[-1] == "    DID NOT RAISE IndexError"


def test_check_tells_a_broken_assertion_where_pytest_is_not_loaded(
    pytester: pytest.Pytester,
):
    script = """
import sys
from footfault import Failure, Patch, check, run

class Store:
    def put(self): pass

store = Store()

def save():
    try:
        store.put()
    except OSError:
        return False
    return True

def never_kept(result):
    assert False, "never"

try:
    check(run(save, [Patch(store.put, failures=[Failure(OSError)])]), never_kept)
except AssertionError as error:
    print(str(error).splitlines()[0])
print("pytest" in sys.modules)
"""
    done = pytester.runpython_c(script)

    assert done.outlines == ["1 broken, of 1 assertions: never kept", "False"]


def test_what_ends_the_runs_early_tells_the_assertions_broken_before_it():
    store = Store()

    def nothing_is_left_unless_saved(result: Result[str]) -> None:
        assert result.return_value == "saved" or not store.objects

    def kept(result: Result[str]) -> None:
        assert result.return_value

    def reads_the_second_of_what_is_there(result: Result[str]) -> None:
        if store.objects:
            store.objects[1]

    with pytest.raises(IndexError) as told:
        check(
            runs_of(store),
            nothing_is_left_unless_saved,
            kept,
            reads_the_second_of_what_is_there,
        )

    notes = told.value.__notes__
    assert notes[:2] == [
        "footfault: broken before this: nothing is left unless saved",
        "footfault: broken: nothing is left unless saved, in 1 of 3 runs, the first:",
    ]
    assert notes[2] == "footfault:     call #1 to Store.put('b') failing with OSError()"
    assert not any("kept" in note for note in notes)


def test_what_run_raises_tells_the_assertions_broken_before_it():
    store = Store()

    def runs() -> Iterator[Result[str]]:
        yield from runs_of(store)
        raise LookupError("no more runs")

    def never_kept(result: Result[str]) -> None:
        raise AssertionError

    with pytest.raises(LookupError) as told:
        check(runs(), never_kept)

    assert told.value.__notes__[:2] == [
        "footfault: broken before this: never kept",
        "footfault: broken: never kept, in 3 of 3 runs, the first:",
    ]


def test_what_ends_the_runs_early_with_no_assertion_broken_is_left_as_it_is():
    store = Store()

    def misspelt(result: Result[str]) -> None:
        raise AttributeError("reslt")

    with pytest.raises(AttributeError) as told:
        check(runs_of(store), misspelt)

    assert not hasattr(told.value, "__notes__")


def test_an_assertion_that_returns_its_condition_is_refused():
    store = Store()

    def both_are_there(result: Result[str]) -> bool:
        return store.objects == ["a", "b"]

    with pytest.raises(TypeError) as refused:
        check(runs_of(store), both_are_there)  # ty: ignore[invalid-argument-type]

    assert str(refused.value) == (
        "The assertion `both are there` returned True. It asserts what must hold,"
        " and returns nothing."
    )


def test_an_assertion_that_is_an_async_def_is_refused_with_nothing_left_unawaited():
    store = Store()

    async def kept(result: Result[str]) -> None:
        assert result.return_value

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(TypeError, match="The assertion `kept` returned <coroutine"):
            check(runs_of(store), kept)  # ty: ignore[invalid-argument-type]


def test_check_without_an_assertion_is_refused_before_any_run():
    store = Store()
    runs = runs_of(store)

    with pytest.raises(TypeError, match="then the assertions to check on them"):
        check(runs)

    assert [result.return_value for result in runs] == ["saved", "failed", "failed"]


def test_what_is_not_a_function_is_refused_as_an_assertion_before_any_run():
    store = Store()
    runs = runs_of(store)

    with pytest.raises(TypeError) as refused:
        check(runs, "nothing is left")  # ty: ignore[invalid-argument-type]

    assert str(refused.value) == (
        "An assertion is a function that takes a result, and not 'nothing is left'."
    )
    assert [result.return_value for result in runs] == ["saved", "failed", "failed"]


def checked_on(assertion: Callable[[Result[str]], None]) -> int:
    """How many of the three runs `check` says an assertion was checked on."""

    def broken(result: Result[str]) -> None:
        raise AssertionError

    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), assertion, broken)
    kept = re.search(r"^ok: .*, in (\d) runs?$", str(told.value), re.MULTILINE)
    return int(kept[1]) if kept else 0


def whole(result: str) -> None:
    assert result in ("saved", "failed")


def assert_whole(result: str) -> None:
    whole(result)


class Whole:
    def __call__(self, result: Result[str]) -> None:
        if result.return_value == "saved":
            assert result.calls()


def in_an_assert(result: Result[str]) -> None:
    if result.return_value == "saved":
        assert all(call.args for call in result.calls()), "a call was given nothing"


def in_a_function_of_its_own(result: Result[str]) -> None:
    def look() -> None:
        assert result.calls()

    if result.return_value == "saved":
        look()


def in_a_helper(result: Result[str]) -> None:
    if result.return_value == "saved":
        whole(result.return_value)


def in_a_library(result: Result[str]) -> None:
    if result.return_value == "saved":
        unittest.TestCase().assertEqual(len(result.calls()), 2)


def in_a_pytest_raises(result: Result[str]) -> None:
    if result.return_value == "saved":
        with pytest.raises(ValueError):
            int(result.return_value)


@pytest.mark.parametrize(
    "assertion",
    [
        in_an_assert,
        in_a_function_of_its_own,
        in_a_helper,
        in_a_library,
        in_a_pytest_raises,
        Whole(),
        Whole().__call__,
        functools.partial(lambda _, result: in_a_helper(result), None),
        lambda result: in_an_assert(result),
    ],
)
def test_a_run_counts_when_the_assertion_gets_to_an_assert(
    assertion: Callable[[Result[str]], None],
):
    assert checked_on(assertion) == 1


@pytest.mark.parametrize(
    "asserts",
    [
        lambda result: whole(result),
        lambda result: assert_whole(result),
    ],
)
def test_an_assert_of_a_helper_does_not_count_for_an_assertion_with_its_own(
    asserts: Callable[[str], None],
):
    """What a helper asserts on the way to a condition is not the assertion."""

    def assertion(result: Result[str]) -> None:
        asserts(result.return_value)
        if result.return_value == "saved":
            assert result.calls()

    assert checked_on(assertion) == 1


def test_an_assertion_can_assert_in_part_through_a_function_named_after_that():
    def assertion(result: Result[str]) -> None:
        if result.return_value == "saved":
            assert result.calls()
        else:
            assert_whole(result.return_value)

    assert checked_on(assertion) == 3


def not_checked(assertion: Callable[[Result[str]], None]) -> str:
    """What `check` tells of an assertion it finds not checked, with the lines of
    its assertions counted from the first of the assertion."""
    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), assertion)
    first = inspect.getsourcelines(assertion)[1]
    lines = str(told.value).splitlines()
    assert lines[0] == "1 not checked, of 1 assertions: assertion"
    return re.sub(r"\d+", lambda line: str(int(line[0]) - first), lines[1])


def test_an_assertion_no_run_got_to_is_told_by_its_line():
    def assertion(result: Result[str]) -> None:
        assert result.calls()
        if result.return_value == "lost":
            assert result.failed_calls()

    assert not_checked(assertion) == (
        "not checked: assertion, as no run got to the `assert` at line 3"
    )


def test_several_assertions_no_run_got_to_are_told_by_their_lines():
    def assertion(result: Result[str]) -> None:
        def look() -> None:
            assert result.calls()

        if result.return_value == "lost":
            assert result.failed_calls()
            assert result.calls()
            look()
        assert result.return_value

    assert not_checked(assertion) == (
        "not checked: assertion, as no run got to the `assert` at line 2, 5, or 6"
    )


def test_check_that_different_runs_got_to_are_all_checked():
    def assertion(result: Result[str]) -> None:
        if result.return_value == "saved":
            assert not result.failed_calls()
        else:
            assert result.failed_calls()
        # Nothing of what is in here is run where there is nothing to look at.
        assert all(call.args for call in result.calls()[2:])

    assert checked_on(assertion) == 3


def test_a_broken_assertion_is_not_told_of_the_assertions_after_it():
    def assertion(result: Result[str]) -> None:
        assert result.return_value == "lost"
        assert result.calls()

    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), assertion)

    assert "not checked" not in str(told.value)


def test_an_assertion_that_loops_over_nothing_is_not_checked():
    def assertion(result: Result[str]) -> None:
        for call in result.calls()[2:]:
            assert call.args

    assert checked_on(assertion) == 0


def test_an_assertion_whose_source_is_not_there_is_taken_at_its_word(tmp_path: Path):
    file = tmp_path / "assertions.py"
    file.write_text(
        "def assertion(result):\n    if result.failed_calls():\n        assert result"
    )
    assertion = runpy.run_path(str(file))["assertion"]

    assert checked_on(assertion) == 2

    file.unlink()

    assert checked_on(assertion) == 3


def test_an_assertion_is_followed_while_other_tools_follow_the_code():
    monitoring = sys.monitoring
    taken = [each for each in range(6) if monitoring.get_tool(each) is None][:-1]
    for each in taken:
        monitoring.use_tool_id(each, "another")
    try:
        assert checked_on(in_an_assert) == 1
    finally:
        for each in taken:
            monitoring.free_tool_id(each)


def test_an_assertion_broken_in_a_helper_is_told_where_the_helper_asserts():
    store = Store()

    def whole(result: str) -> None:
        assert result == "saved"

    def the_result_is_whole(result: Result[str]) -> None:
        whole(result.return_value)

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), the_result_is_whole)

    assert re.search(
        r'^    broken at tests/test_check\.py:\d+: assert result == "saved"$',
        str(told.value),
        re.MULTILINE,
    )


def test_pytest_shows_the_assertions_and_no_run_besides(pytester: pytest.Pytester):
    pytester.makepyfile(
        """
from footfault import Failure, Patch, check, run


class Bucket:
    def __init__(self):
        self.objects = set()

    def put(self, name):
        self.objects.add(name)


def publish(bucket):
    try:
        bucket.put("a")
        bucket.put("b")
    except OSError:
        return False
    return True


def test_publish():
    bucket = Bucket()

    def all_is_there_once_published(result):
        if result.return_value:
            assert bucket.objects == {"a", "b"}

    def nothing_is_there_unless_published(result):
        if not result.return_value:
            assert bucket.objects == set()

    check(
        run(
            lambda: publish(bucket),
            [Patch(bucket.put, failures=[Failure(OSError)])],
            reset=[bucket],
        ),
        all_is_there_once_published,
        nothing_is_there_unless_published,
    )
"""
    )

    shown = pytester.runpytest_inprocess()

    shown.assert_outcomes(failed=1)
    shown.stdout.fnmatch_lines(
        [
            "E * 1 broken, of 2 assertions: nothing is there unless published",
            "E * ok: all is there once published, in 1 run",
            "E * broken: nothing is there unless published, in 1 of 2 runs, the first:",
            "E *     call #1 to Bucket.put('b') failing with OSError()",
            "E *     call #1 was made at test_*.py:15 in publish",
            "E *         from test_*.py:* in <lambda>",
            "E *     after that: no more calls",
            "E *     the target returned False",
            "E *     broken at test_*.py:30: assert bucket.objects == set()",
            "E *     assert {'a'} == set()",
        ]
    )
    assert "E   footfault:" not in shown.stdout.str()


class Shown:
    """What pytest shows by a repr of a given length."""

    def __init__(self, length: int) -> None:
        self.said = "<" + "".join(chr(97 + at % 26) for at in range(length - 2)) + ">"

    def __repr__(self) -> str:
        return self.said


@pytest.mark.parametrize("length", [9, 239, 240, 241, 242, 500])
def test_the_run_pytest_shows_is_told_as_result(length: int):
    result = Shown(length)
    lines = {
        "assert 1 == 2": "assert 1 == 2",
        f"found = {result!r}": f"found = {result!r}",
        "": "",
        f" +  where 1 = {saferepr(result)}.return_value": (
            " +  where 1 = result.return_value"
        ),
        f" +    where 2 = {result!r}.calls()": " +    where 2 = result.calls()",
        " +  where 3 = other.return_value": " +  where 3 = other.return_value",
    }
    for said in (list(lines), list(lines)[::-1], []):
        assert _without(repr(result), said) == [lines[line] for line in said]


def test_names_are_said_in_order_with_an_or_before_the_last():
    names = ["one", "two", "three", "four", "five"]
    for most in range(len(names) + 1):
        said = _either(names[:most])

        assert re.findall(r"\w+", said.replace(" or ", " ")) == names[:most]
        assert said.count(" or ") == (most > 1)
        assert said.count(",") == (most - 1 if most > 2 else 0)
        assert said.endswith(names[most - 1] if most else "")


def checked() -> list[_Checked]:
    def it_is_sent() -> None: ...

    def it_is_kept() -> None: ...

    return [
        _Checked(assertion, runs, broken, left, ["first", "  second"])
        for assertion in (it_is_sent, it_is_kept)
        for runs in range(3)
        for broken in range(runs + 1)
        for left in ([], [3], [3, 4, 9])
    ]


def test_runs_are_counted_in_words():
    for each in checked():
        number, word = _runs(each).split(" ")
        assert int(number) == each.runs
        assert word == ("run" if each.runs == 1 else "runs")


def test_a_broken_assertion_is_told_with_all_of_its_first_run():
    for each in checked():
        head, *rest = _broken(each)
        assert head.startswith(
            f"broken: {each.name}, in {each.broken} of {_runs(each)}"
        )
        assert [line.removeprefix("    ") for line in rest] == each.first


def test_a_report_counts_the_assertions_and_tells_of_each():
    every = checked()
    for one in every:
        for other in every:
            for made in (0, 2):
                head, *lines = _report([one, other], made).splitlines()

                told = [line for line in lines if not line.startswith("    ")]
                assert len(told) == 2
                for each, line in zip((one, other), told, strict=True):
                    kind, _, rest = line.partition(": ")
                    assert rest.startswith(each.name)
                    if not each.runs or each.left:
                        assert kind == "not checked"
                        assert all(str(at) in rest for at in each.left if each.runs)
                    else:
                        assert kind == ("broken" if each.broken else "ok")
                broken = [each.name for each in (one, other) if each.broken]
                assert (f"{len(broken)} broken" in head) is bool(broken)
                assert "of 2 assertions" in head
                assert all(name in head.partition("assertions: ")[2] for name in broken)


def test_a_message_that_cannot_be_put_together_is_told_as_it_was_given():
    record = logging.LogRecord("a", logging.ERROR, "", 1, "%d left", (1,), None)
    failures = [
        Failure(TypeError("not enough arguments for format string")),
        Failure(ValueError("unsupported format character")),
        Failure(KeyError("name")),
    ]
    patches = [Patch(logging.LogRecord.getMessage, failures=failures)]
    for result in run(_message, patches, args=[record]):
        assert result.raised is None
        assert result.return_value == (
            "'%d left' % (1,)" if result.failures() else "1 left"
        )


class Runs:
    """Runs that log as they are made, and what an assertion looks at."""

    def __init__(self) -> None:
        self.made = 0
        self.checked = 0

    def __iter__(self) -> Runs:
        return self

    def __next__(self) -> Result[str]:
        if self.made == 3:
            raise StopIteration
        log.warning("run %d", self.made)
        self.made += 1
        return Result()

    def is_whole(self) -> bool:
        return True


def test_the_next_run_is_given_with_its_log_and_the_logging_is_left_as_it_was():
    runs = Runs()
    before = list(logging.getLogger().handlers)
    patches = [
        Patch(Runs.__next__, failures=[Failure(StopIteration), Failure(KeyError)])
    ]
    for result in run(_next_run, patches, args=[runs], reset=[runs]):
        assert logging.getLogger().handlers == before
        if not result.failures():
            made, logged = result.return_value
            assert isinstance(made, Result)
            assert logged == ["WARNING test_check: run 0"]
        elif result.failures()[0].effect is StopIteration:
            assert result.return_value == (None, [])
        else:
            assert isinstance(result.raised, KeyError)


def test_every_assertion_is_checked_on_every_run_until_something_else_is_raised():
    runs = Runs()

    def each_is_whole(_: Result[str]) -> None:
        assert runs.is_whole()

    def each_is_made(_: Result[str]) -> None:
        runs.checked += 1
        assert runs.checked == runs.made

    before = list(logging.getLogger().handlers)
    broken = Failure(AssertionError("half"))
    stopped = Failure(KeyError("oops"))
    patches = [
        Patch(Runs.__next__, failures=[stopped]),
        Patch(runs.is_whole, failures=[broken, stopped]),
    ]
    for result in run(
        check, patches, args=[runs, each_is_whole, each_is_made], reset=[runs]
    ):
        failures = result.failures()
        assert logging.getLogger().handlers == before
        if stopped in failures:
            assert result.raised is stopped.effect
            # The one after it is not checked on the run where the first raised it.
            in_an_assertion = result.failed_calls()[-1].function == runs.is_whole
            assert runs.checked == runs.made - in_an_assertion
            notes = "\n".join(getattr(result.raised, "__notes__", []))
            assert ("broken before this: each is whole" in notes) == (
                broken in failures
            )
            continue
        assert (runs.made, runs.checked) == (3, 3)
        if failures:
            assert isinstance(result.raised, AssertionError)
            assert "broken: each is whole" in str(result.raised)
            assert "ok: each is made, in 3 runs" in str(result.raised)
        else:
            assert result.return_value == 3
