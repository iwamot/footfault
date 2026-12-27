"""Promises checked on every run by `check`, and what it tells of them."""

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

from footfault import Boundary, Case, cases, check, raises, restores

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


def given_a_result(case: Case[str]) -> None:
    assert case.result


def runs_of(store: Store) -> Iterator[Case[str]]:
    return cases(
        lambda: save(store),
        [Boundary(store, "put", failures=[raises(OSError)])],
        before=restores(store),
    )


def test_each_promise_is_called_after_each_run_in_the_order_given():
    store = Store()
    seen: list[tuple[str, str, list[str]]] = []

    def first(case: Case[str]) -> None:
        seen.append(("first", str(case.result), list(store.objects)))
        assert case.result

    def second(case: Case[str]) -> None:
        seen.append(("second", str(case.result), list(store.objects)))
        assert case.result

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

    def only_about_saving(case: Case[str]) -> None:
        if case.result == "saved":
            assert store.objects

    runs = runs_of(store)

    assert check(runs_of(store), only_about_saving) == 3
    assert next(runs).result == "saved"
    assert check(runs, given_a_result) == 2


def test_a_broken_promise_is_told_by_name_with_the_first_run_that_broke_it():
    store = Store()

    def a_result_is_given(case: Case[str]) -> None:
        assert case.result

    def nothing_is_left_unless_saved(case: Case[str]) -> None:
        assert case.result == "saved" or not store.objects, "left behind"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), a_result_is_given, nothing_is_left_unless_saved)

    lines = str(told.value).splitlines()
    assert lines[:3] == [
        "1 broken, of 2 promises: nothing is left unless saved",
        "kept: a result is given, in 3 runs",
        "broken: nothing is left unless saved, in 1 of 3 runs, the first:",
    ]
    assert lines[3] == "    call #1 to Store.put('b') failing with OSError()"
    assert lines[4].startswith("    call #1 was made at tests/test_promises.py:")
    assert lines[5].startswith("        from tests/test_promises.py:")
    assert lines[6:8] == [
        "    after that: no more calls",
        "    the target returned 'failed'",
    ]
    assert re.fullmatch(
        r"    broken at tests/test_promises\.py:\d+:"
        r' assert case\.result == "saved" or not store\.objects, "left behind"',
        lines[8],
    )
    assert lines[9].startswith("    left behind")


def shown_of_the_case(told: pytest.ExceptionInfo[AssertionError]) -> list[str]:
    """The lines on which pytest explains a value an assertion read."""
    return [line.strip() for line in str(told.value).splitlines() if "where" in line]


def test_the_run_is_told_once_and_not_again_where_pytest_shows_the_case():
    store = Store()

    def every_save_is_whole(case: Case[str]) -> None:
        assert case.result != "failed", f"broken by {case}"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), every_save_is_whole)

    run = "call #0 to Store.put('a') failing with OSError()"
    assert shown_of_the_case(told) == ["+  where 'failed' = case.result"]
    # What the promise itself says of the run is its own to say.
    assert [line.strip() for line in str(told.value).splitlines() if run in line] == [
        run,
        f"broken by {run}",
    ]


def test_a_run_too_long_for_pytest_to_show_whole_is_not_told_again_either():
    store = Store()
    long = raises(lambda: OSError("disk full " * 40))

    def every_save_is_whole(case: Case[str]) -> None:
        assert case.result != "failed"

    with pytest.raises(AssertionError) as told:
        check(
            cases(lambda: save(store), [Boundary(store, "put", failures=[long])]),
            every_save_is_whole,
        )

    assert len(str(told.value).splitlines()[2].strip()) > 240
    assert shown_of_the_case(told) == ["+  where 'failed' = case.result"]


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


def logging_runs_of(store: Store, lines: int = 1) -> Iterator[Case[str]]:
    return cases(
        lambda: logging_save(store, lines),
        [Boundary(store, "put", failures=[raises(lambda: OSError("disk full"))])],
        before=restores(store),
    )


def test_a_broken_promise_is_told_with_what_its_first_run_logged():
    store = Store()

    def nothing_is_left_half_saved(case: Case[str]) -> None:
        assert len(store.objects) != 1

    with pytest.raises(AssertionError) as told:
        check(logging_runs_of(store), nothing_is_left_half_saved)

    # The run that failed the first put logged too, and is not the one told.
    lines = str(told.value).splitlines()
    at = lines.index("    the run logged:")
    assert lines[at + 1 : at + 5] == [
        "        WARNING test_promises: could not save, with 1 put (0)",
        "        ERROR test_promises: gave up",
        "        for now",
        "        OSError: disk full",
    ]
    assert lines[at + 5].startswith("    broken at ")


def test_a_run_that_logged_nothing_is_told_without_a_log():
    store = Store()

    def one_put_never_fails(case: Case[str]) -> None:
        assert case.result == "saved"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), one_put_never_fails)

    assert "logged" not in str(told.value)


def test_a_long_log_is_told_by_its_last_lines():
    store = Store()

    def nothing_is_left_half_saved(case: Case[str]) -> None:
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

    def raising(case: Case[str]) -> None:
        raise KeyError("oops")

    with pytest.raises(KeyError):
        check(logging_runs_of(store), raising)
    check(logging_runs_of(store), given_a_result)

    assert logging.getLogger().handlers == before


def test_a_broken_promise_keeps_neither_the_others_nor_the_later_runs_from_going():
    store = Store()
    results: list[str] = []

    def never_kept(case: Case[str]) -> None:
        raise AssertionError

    def looked_at(case: Case[str]) -> None:
        results.append(case.result)
        assert case.result

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), never_kept, looked_at)

    assert results == ["saved", "failed", "failed"]
    assert "broken: never kept, in 3 of 3 runs, the first:" in str(told.value)
    assert "    no call failing" in str(told.value)


def test_a_promise_is_checked_only_on_the_runs_it_holds_for():
    store = Store()
    checked: list[str] = []

    def a_failure_leaves_at_most_one_object(case: Case[str]) -> None:
        if case.failed_calls:
            checked.append(str(case))
            assert len(store.objects) < 2

    check(runs_of(store), a_failure_leaves_at_most_one_object)

    assert checked == [
        "call #0 to Store.put('a') failing with OSError()",
        "call #1 to Store.put('b') failing with OSError()",
    ]


def test_a_promise_left_with_no_run_is_told_like_a_broken_one():
    store = Store()

    def kept(case: Case[str]) -> None:
        assert case.result

    def about_a_third_put(case: Case[str]) -> None:
        if len(case.calls) > 2:
            assert store.objects

    def broken(case: Case[str]) -> None:
        assert case.result == "saved"

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), kept, about_a_third_put, broken)

    lines = str(told.value).splitlines()
    assert lines[0] == (
        "1 broken and 1 not checked, of 3 promises: broken, about a third put"
    )
    assert lines[1:4] == [
        "kept: kept, in 3 runs",
        "not checked: about a third put, as no run got to an `assert` in it",
        "broken: broken, in 2 of 3 runs, the first:",
    ]


def test_with_the_first_run_taken_the_promises_are_checked_on_the_rest():
    store = Store()
    results: list[str] = []
    runs = runs_of(store)
    assert next(runs).result == "saved"

    def failed(case: Case[str]) -> None:
        results.append(case.result)
        assert case.result == "failed"

    check(runs, failed)

    assert results == ["failed", "failed"]


def test_with_no_run_left_every_promise_is_told_as_not_checked():
    def a_single_run(case: Case[str]) -> None:
        assert case.result

    with pytest.raises(AssertionError) as told:
        check([], a_single_run)

    assert str(told.value).splitlines() == [
        "1 not checked, of 1 promises: a single run",
        "not checked: a single run, as there was no run",
    ]


def test_one_run_is_counted_as_one():
    store = Store()

    def kept(case: Case[str]) -> None:
        assert case.result

    def broken(case: Case[str]) -> None:
        raise AssertionError("no")

    with pytest.raises(AssertionError) as told:
        check([next(runs_of(store))], kept, broken)

    assert "kept: kept, in 1 run\n" in str(told.value)
    assert "broken: broken, in 1 of 1 run, the first:" in str(told.value)


def test_a_promise_with_no_name_of_its_own_is_told_by_what_it_is():
    store = Store()

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), lambda case: None)

    assert re.fullmatch(
        r"1 not checked, of 1 promises: <function .*<lambda>>",
        str(told.value).splitlines()[0],
    )


def test_what_a_promise_raises_other_than_from_an_assert_gets_out():
    store = Store()
    results: list[str] = []

    def misspelt(case: Case[str]) -> None:
        results.append(case.result)
        raise AttributeError("reslt")

    with pytest.raises(AttributeError, match="reslt"):
        check(runs_of(store), misspelt)

    assert results == ["saved"]


def test_pytest_fail_breaks_a_promise_as_an_assert_does():
    store = Store()
    results: list[str] = []

    def nothing_is_left_unless_saved(case: Case[str]) -> None:
        if case.result != "saved" and store.objects:
            pytest.fail("left behind")

    def looked_at(case: Case[str]) -> None:
        results.append(case.result)
        assert case.result

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), nothing_is_left_unless_saved, looked_at)

    assert results == ["saved", "failed", "failed"]
    lines = str(told.value).splitlines()
    assert lines[1] == "broken: nothing is left unless saved, in 1 of 1 run, the first:"
    assert re.fullmatch(
        r'    broken at tests/test_promises\.py:\d+: pytest\.fail\("left behind"\)',
        lines[-3],
    )
    assert lines[-2:] == ["    left behind", "kept: looked at, in 3 runs"]


def test_a_pytest_raises_in_which_nothing_was_raised_breaks_a_promise():
    store = Store()

    def no_second_object_is_there(case: Case[str]) -> None:
        with pytest.raises(IndexError):
            store.objects[1]

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), no_second_object_is_there)

    lines = str(told.value).splitlines()
    assert lines[1] == "broken: no second object is there, in 1 of 3 runs, the first:"
    assert lines[2] == "    no call failing"
    assert re.fullmatch(
        r"    broken at tests/test_promises\.py:\d+: with pytest\.raises\(IndexError\):",
        lines[-2],
    )
    assert lines[-1] == "    DID NOT RAISE IndexError"


def test_check_tells_a_broken_promise_where_pytest_is_not_loaded(
    pytester: pytest.Pytester,
):
    script = """
import sys
from footfault import Boundary, cases, check, raises

class Store:
    def put(self): pass

store = Store()

def save():
    try:
        store.put()
    except OSError:
        return False
    return True

def never_kept(case):
    assert False, "never"

try:
    check(cases(save, [Boundary(store, "put", failures=[raises(OSError)])]), never_kept)
except AssertionError as error:
    print(str(error).splitlines()[0])
print("pytest" in sys.modules)
"""
    done = pytester.runpython_c(script)

    assert done.outlines == ["1 broken, of 1 promises: never kept", "False"]


def test_what_ends_the_runs_early_tells_the_promises_broken_before_it():
    store = Store()

    def nothing_is_left_unless_saved(case: Case[str]) -> None:
        assert case.result == "saved" or not store.objects

    def kept(case: Case[str]) -> None:
        assert case.result

    def reads_the_second_of_what_is_there(case: Case[str]) -> None:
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


def test_what_cases_raises_tells_the_promises_broken_before_it():
    store = Store()

    def runs() -> Iterator[Case[str]]:
        yield from runs_of(store)
        raise LookupError("no more runs")

    def never_kept(case: Case[str]) -> None:
        raise AssertionError

    with pytest.raises(LookupError) as told:
        check(runs(), never_kept)

    assert told.value.__notes__[:2] == [
        "footfault: broken before this: never kept",
        "footfault: broken: never kept, in 3 of 3 runs, the first:",
    ]


def test_what_ends_the_runs_early_with_no_promise_broken_is_left_as_it_is():
    store = Store()

    def misspelt(case: Case[str]) -> None:
        raise AttributeError("reslt")

    with pytest.raises(AttributeError) as told:
        check(runs_of(store), misspelt)

    assert not hasattr(told.value, "__notes__")


def test_a_promise_that_returns_its_condition_is_refused():
    store = Store()

    def both_are_there(case: Case[str]) -> bool:
        return store.objects == ["a", "b"]

    with pytest.raises(TypeError) as refused:
        check(runs_of(store), both_are_there)  # ty: ignore[invalid-argument-type]

    assert str(refused.value) == (
        "The promise `both are there` returned True. A promise asserts what must"
        " hold, and returns nothing."
    )


def test_a_promise_that_is_an_async_def_is_refused_with_nothing_left_unawaited():
    store = Store()

    async def kept(case: Case[str]) -> None:
        assert case.result

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(TypeError, match="The promise `kept` returned <coroutine"):
            check(runs_of(store), kept)  # ty: ignore[invalid-argument-type]


def test_check_without_a_promise_is_refused_before_any_run():
    store = Store()
    runs = runs_of(store)

    with pytest.raises(TypeError, match="then the promises to check on them"):
        check(runs)

    assert [case.result for case in runs] == ["saved", "failed", "failed"]


def test_what_is_not_a_function_is_refused_as_a_promise_before_any_run():
    store = Store()
    runs = runs_of(store)

    with pytest.raises(TypeError) as refused:
        check(runs, "nothing is left")  # ty: ignore[invalid-argument-type]

    assert str(refused.value) == (
        "A promise is a function that takes a case, and not 'nothing is left'."
    )
    assert [case.result for case in runs] == ["saved", "failed", "failed"]


def checked_on(promise: Callable[[Case[str]], None]) -> int:
    """How many of the three runs `check` says a promise was checked on."""

    def broken(case: Case[str]) -> None:
        raise AssertionError

    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), promise, broken)
    kept = re.search(r"^kept: .*, in (\d) runs?$", str(told.value), re.MULTILINE)
    return int(kept[1]) if kept else 0


def whole(result: str) -> None:
    assert result in ("saved", "failed")


def assert_whole(result: str) -> None:
    whole(result)


class Whole:
    def __call__(self, case: Case[str]) -> None:
        if case.result == "saved":
            assert case.calls


def in_an_assert(case: Case[str]) -> None:
    if case.result == "saved":
        assert all(call.args for call in case.calls), "a call was given nothing"


def in_a_function_of_its_own(case: Case[str]) -> None:
    def look() -> None:
        assert case.calls

    if case.result == "saved":
        look()


def in_a_helper(case: Case[str]) -> None:
    if case.result == "saved":
        whole(case.result)


def in_a_library(case: Case[str]) -> None:
    if case.result == "saved":
        unittest.TestCase().assertEqual(len(case.calls), 2)


def in_a_pytest_raises(case: Case[str]) -> None:
    if case.result == "saved":
        with pytest.raises(ValueError):
            int(case.result)


@pytest.mark.parametrize(
    "promise",
    [
        in_an_assert,
        in_a_function_of_its_own,
        in_a_helper,
        in_a_library,
        in_a_pytest_raises,
        Whole(),
        Whole().__call__,
        functools.partial(lambda _, case: in_a_helper(case), None),
        lambda case: in_an_assert(case),
    ],
)
def test_a_run_counts_when_the_promise_gets_to_an_assertion(
    promise: Callable[[Case[str]], None],
):
    assert checked_on(promise) == 1


@pytest.mark.parametrize(
    "asserts",
    [
        lambda result: whole(result),
        lambda result: assert_whole(result),
    ],
)
def test_an_assertion_of_a_helper_does_not_count_for_a_promise_with_its_own(
    asserts: Callable[[str], None],
):
    """What a helper asserts on the way to a condition is not the promise."""

    def promise(case: Case[str]) -> None:
        asserts(case.result)
        if case.result == "saved":
            assert case.calls

    assert checked_on(promise) == 1


def test_a_promise_can_assert_in_part_through_a_function_named_after_that():
    def promise(case: Case[str]) -> None:
        if case.result == "saved":
            assert case.calls
        else:
            assert_whole(case.result)

    assert checked_on(promise) == 3


def not_checked(promise: Callable[[Case[str]], None]) -> str:
    """What `check` tells of a promise it finds not checked, with the lines of
    its assertions counted from the first of the promise."""
    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), promise)
    first = inspect.getsourcelines(promise)[1]
    lines = str(told.value).splitlines()
    assert lines[0] == "1 not checked, of 1 promises: promise"
    return re.sub(r"\d+", lambda line: str(int(line[0]) - first), lines[1])


def test_an_assertion_no_run_got_to_is_told_by_its_line():
    def promise(case: Case[str]) -> None:
        assert case.calls
        if case.result == "lost":
            assert case.failed_calls

    assert not_checked(promise) == (
        "not checked: promise, as no run got to the `assert` at line 3"
    )


def test_several_assertions_no_run_got_to_are_told_by_their_lines():
    def promise(case: Case[str]) -> None:
        def look() -> None:
            assert case.calls

        if case.result == "lost":
            assert case.failed_calls
            assert case.calls
            look()
        assert case.result

    assert not_checked(promise) == (
        "not checked: promise, as no run got to the `assert` at line 2, 5, or 6"
    )


def test_assertions_that_different_runs_got_to_are_all_checked():
    def promise(case: Case[str]) -> None:
        if case.result == "saved":
            assert not case.failed_calls
        else:
            assert case.failed_calls
        # Nothing of what is in here is run where there is nothing to look at.
        assert all(call.args for call in case.calls[2:])

    assert checked_on(promise) == 3


def test_a_broken_promise_is_not_told_of_the_assertions_after_it():
    def promise(case: Case[str]) -> None:
        assert case.result == "lost"
        assert case.calls

    with pytest.raises(AssertionError) as told:
        check(runs_of(Store()), promise)

    assert "not checked" not in str(told.value)


def test_a_promise_that_loops_over_nothing_is_not_checked():
    def promise(case: Case[str]) -> None:
        for call in case.calls[2:]:
            assert call.args

    assert checked_on(promise) == 0


def test_a_promise_whose_source_is_not_there_is_taken_at_its_word(tmp_path: Path):
    file = tmp_path / "promises.py"
    file.write_text(
        "def promise(case):\n    if case.failed_calls:\n        assert case"
    )
    promise = runpy.run_path(str(file))["promise"]

    assert checked_on(promise) == 2

    file.unlink()

    assert checked_on(promise) == 3


def test_a_promise_is_followed_while_other_tools_follow_the_code():
    monitoring = sys.monitoring
    taken = [each for each in range(6) if monitoring.get_tool(each) is None][:-1]
    for each in taken:
        monitoring.use_tool_id(each, "another")
    try:
        assert checked_on(in_an_assert) == 1
    finally:
        for each in taken:
            monitoring.free_tool_id(each)


def test_a_promise_broken_in_a_helper_is_told_where_the_helper_asserts():
    store = Store()

    def whole(result: str) -> None:
        assert result == "saved"

    def the_result_is_whole(case: Case[str]) -> None:
        whole(case.result)

    with pytest.raises(AssertionError) as told:
        check(runs_of(store), the_result_is_whole)

    assert re.search(
        r'^    broken at tests/test_promises\.py:\d+: assert result == "saved"$',
        str(told.value),
        re.MULTILINE,
    )


def test_pytest_shows_the_promises_and_no_case_besides(pytester: pytest.Pytester):
    pytester.makepyfile(
        """
from footfault import Boundary, cases, check, raises, restores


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

    def all_is_there_once_published(case):
        if case.result:
            assert bucket.objects == {"a", "b"}

    def nothing_is_there_unless_published(case):
        if not case.result:
            assert bucket.objects == set()

    check(
        cases(
            lambda: publish(bucket),
            [Boundary(bucket, "put", failures=[raises(OSError)])],
            before=restores(bucket),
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
            "E * 1 broken, of 2 promises: nothing is there unless published",
            "E * kept: all is there once published, in 1 run",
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
