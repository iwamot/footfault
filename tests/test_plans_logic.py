"""Which run comes next and which calls it fails, from calls written by hand."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Iterator, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import combinations, pairwise, permutations, product
from weakref import ref

from footfault import Call, Failure, Patch, Result
from footfault._plans_logic import (
    _MOST_TRIES,
    _brought_about,
    _choose,
    _equal,
    _every,
    _given,
    _is_try,
    _made_at,
    _meets,
    _next_plans,
    _Plan,
    _Start,
    _tries,
    _without_contents,
)

FULL, GONE = Failure(OSError), Failure(KeyError)
WAYS = [FULL, GONE]
COPY = Patch(shutil.copy, failures=WAYS)
RUN = Patch(subprocess.run, failures=WAYS)

# A patch, and the line it is called from.
type Made = tuple[Patch, int]
A, A2, B = (COPY, 1), (COPY, 2), (RUN, 3)
ROWS = [row for size in range(4) for row in product([A, A2, B], repeat=size)]


def result_of(
    made: Sequence[Made],
    failed: dict[int, Failure] | None = None,
    ways: Sequence[Failure] = WAYS,
) -> Result[object]:
    failed = failed or {}
    result = Result[object](
        _calls=[
            Call(patch, (nth,), {"nth": nth}, None, failed.get(nth), ways)
            for nth, (patch, _) in enumerate(made)
        ]
    )
    result._code = [(("app.py", line, "main"),) for _, line in made]
    return result


# --- the whole choice, for code of a few statements ----------------------------


@dataclass(frozen=True)
class Statement:
    """A call, and what the code does once it fails: it stops, goes on, tries it
    again some times and then stops, or makes another call and then stops."""

    made: Made
    then: str


def codes() -> Iterator[list[Statement]]:
    for size in range(4):
        for patches in product([COPY, RUN], repeat=size):
            for thens in product(["stop", "go on", "again", "clean"], repeat=size):
                yield [
                    Statement((patch, 10 * nth), then)
                    for nth, (patch, then) in enumerate(
                        zip(patches, thens, strict=True)
                    )
                ]


def ran(code: Sequence[Statement], starts: Sequence[_Start]) -> Result[object]:
    """The run of `code` that fails what `starts` say."""
    made: list[Made] = []
    failed: dict[int, Failure] = {}

    def fails(call: Made) -> bool:
        at = len(made)
        made.append(call)
        for start in starts:
            again = start.tries is not None and at >= start.tries.at
            if at in start.planned or (
                (again and call == made[start.at])
                or (start.every and at >= start.at and call[0] is made[start.at][0])
            ):
                failed[at] = start.failure
                return True
        return False

    for statement in code:
        _, line = statement.made
        if not fails(statement.made) or statement.then == "go on":
            continue
        if statement.then == "clean":
            fails((RUN, line + 1))
        if statement.then != "again" or all(fails(statement.made) for _ in range(2)):
            break
    result = result_of(made, failed)
    # A path is where the code goes from one line to the next.
    lines = [0, *(line for _, line in made), -1]
    result._paths = {("app.py", one, "to", other) for one, other in pairwise(lines)}
    return result


def test_every_call_the_code_ever_makes_is_failed_in_every_way_and_no_run_is_twice():
    for code in codes():
        happy = ran(code, [])
        results = [happy]
        plans: list[_Plan] = []
        choosing = _choose(happy)
        plan = next(choosing)
        while plan is not None:
            plans.append(plan)
            assert len(plans) < 200
            results.append(ran(code, plan.starts))
            plan = choosing.send(results[-1])

        # First come those that fail one call of the run with nothing failing.
        alone = [(at, way) for at in range(len(happy._calls)) for way in WAYS]
        firsts = plans[: len(alone)]
        assert [(plan.at, plan.failure) for plan in firsts] == alone
        assert all(len(plan.starts) == 1 for plan in firsts)
        # Each fails what it is planned to.
        for plan, result in zip(plans, results[1:], strict=True):
            assert result._calls[plan.at].failure is plan.failure
        failed = [
            tuple((at, call.failure) for at, call in enumerate(each._calls))
            for each in results
        ]
        assert len(set(failed)) == len(failed)
        ever = {
            (*_made_at(result, at), way)
            for result in results
            for at in range(len(result._calls))
            for way in WAYS
        }
        met = {
            (*_made_at(result, at), call.failure)
            for result in results
            for at, call in enumerate(result._calls)
        }
        assert ever <= met


# --- its parts ------------------------------------------------------------------


def test_what_a_failure_brought_about_is_failed_next():
    for after in ROWS:
        for new_path, reached in product([True, False], [set(), {(RUN, None)}]):
            for ways in ([FULL], [GONE], WAYS):
                happy = result_of([A], ways=[FULL])
                plan = _Plan(happy, 0, [_Start(0, FULL)])
                result = result_of([A, *after], {0: FULL}, ways)

                following = list(
                    _next_plans(plan, result, new_path, {(COPY, None), *reached})
                )

                tries = [at for at, made in enumerate(after, 1) if made == A]
                others = [at for at, made in enumerate(after, 1) if made != A]
                again = [each for each in following if each.starts[0].tries]
                assert [each.at for each in again] == (
                    tries[:1] if FULL in ways else []
                )
                assert all(len(each.starts) == 1 for each in again)
                as_well = [each for each in following if not each.starts[0].tries]
                assert all(each.starts[0] == plan.starts[0] for each in as_well)
                assert sorted({each.at for each in as_well}) == others
                for at in others:
                    here = [each for each in as_well if each.at == at]
                    is_new = new_path or (after[at - 1] == B and not reached)
                    assert [each.probe for each in here] == [not is_new] * len(here)
                    # One that no new path led to fails in one way, and keeps the
                    # others for when that opens one.
                    if not is_new:
                        assert len(here) == 1
                        here += here[0].left
                    assert [each.failure for each in here] == ways


def test_all_calls_alike_fail_together_where_the_code_goes_on_to_others():
    for made in ROWS:
        happy = result_of(made)
        for at, way in product(range(len(made)), WAYS):
            start = _Start(at, way)
            alike = [n for n, (patch, _) in enumerate(made) if patch is made[at][0]]
            for end in range(at + 1, len(made) + 1):
                result = result_of(made[:end], {at: way})
                found = list(_every(happy, _Plan(happy, at, [start]), result))

                goes_on = any(at < n < end for n in alike)
                assert len(found) == goes_on
                for where, plan in found:
                    assert where == tuple(alike)
                    assert (plan.at, plan.failure) == (at, way)
                    (every,) = plan.starts
                    assert every.every == sum(n >= at for n in alike)
            whole = result_of(made, {at: way})
            for starts in ([start, start], [replace(start, every=1)]):
                assert not list(_every(happy, _Plan(happy, at, starts), whole))


def test_what_is_put_in_after_a_failure_is_what_it_brought_about():
    for before in ROWS[1:]:
        for at, more in product(range(len(before)), ROWS[:13]):
            made = [*before[: at + 1], *more, *before[at + 1 :]]
            over = _brought_about(result_of(before), result_of(made, {at: FULL}), at)

            assert len(over) == len(more)
            assert all(each > at for each in over)
            left = [each for n, each in enumerate(made) if n not in over]
            assert left == list(before)
            assert _brought_about(result_of(before), result_of(before), at) == []


def test_other_tasks_may_take_turns_in_any_order():
    async def tasks() -> tuple[object, object]:
        return asyncio.current_task(), asyncio.create_task(asyncio.sleep(0))

    mine, other = asyncio.run(tasks())

    def of_tasks(made: Sequence[Made]) -> Result[object]:
        # The first call is of the task that meets the failure.
        result = result_of([A, *made], {0: FULL})
        result._calls = [
            replace(call, _task=ref(other if at else mine))
            for at, call in enumerate(result._calls)
        ]
        return result

    for row in ROWS:
        for order in set(permutations(row)):
            assert _brought_about(of_tasks(row), of_tasks(order), 0) == []
            for more in (A, B):
                over = _brought_about(of_tasks(row), of_tasks([*order, more]), 0)
                assert [([A, *order, more])[at] for at in over] == [more]


type Arguments = tuple[tuple[object, ...], dict[str, object]]
ARGS: list[tuple[object, ...]] = [(), (1,), (2,), (1, 2), (1, 3)]
KWARGS: list[dict[str, object]] = [{}, {"to": 1}, {"to": 2}, {"by": 1}]
ARGUMENTS: list[Arguments] = list(product(ARGS, KWARGS))


def test_a_try_shares_with_the_first_two_what_they_have_in_common():
    lines = [(("app.py", 1, "main"),), (("app.py", 2, "main"),)]
    for given in product(ARGUMENTS, repeat=2):
        result = result_of([A, A])
        result._calls = [
            replace(call, args=args, kwargs=kwargs)
            for call, (args, kwargs) in zip(result._calls, given, strict=True)
        ]
        tries = _tries(result, 0, 1)
        start = _Start(0, FULL, tries)
        assert start.planned == (0, 1)
        assert tries.alike is (given[0] == given[1] != ((), {}))
        for patch, (args, kwargs), line in product((COPY, RUN), ARGUMENTS, lines):
            again = _is_try(result, start, Call(patch, args, kwargs, _lines=line))

            if patch is not COPY:
                assert not again
            elif (args, kwargs) == given[1]:
                # The second is one from its own line, and from any where the
                # first was given the same.
                assert again is (line == lines[0] or tries.alike)
            elif tries.alike:
                assert not again
            assert not _is_try(result, _Start(0, FULL), Call(patch, args, kwargs))
            every = _is_try(result, _Start(0, FULL, every=2), Call(patch, args, kwargs))
            assert every is (patch is COPY)
            assert not _is_try(result, _Start(2, FULL, every=2), Call(patch, (), {}))


def test_calls_are_given_alike_whatever_the_values_and_the_order_of_the_names():
    values: list[object] = [None, 1, [1]]
    for size, names in product(range(4), [(), ("to",), ("by",), ("to", "by")]):
        some = _given(Call(COPY, (0,) * size, dict.fromkeys(names, 0)))
        for value, order in product(values, permutations(names)):
            args = (value,) * size
            kwargs: dict[str, object] = dict.fromkeys(order, value)
            assert _given(Call(RUN, args, kwargs)) == some

            # One more of either makes it another.
            assert _given(Call(RUN, (*args, value), kwargs)) != some
            assert _given(Call(RUN, args, {**kwargs, "more": value})) != some
            assert kwargs == dict.fromkeys(order, value)


def test_values_are_equal_to_themselves_and_their_copies_and_to_no_others():
    values = [None, 0, 2.5, "", "a", b"a", (), (1,), [1], {"a": 1}, {1}, float("nan")]
    for (nth, one), (at, other) in product(enumerate(values), repeat=2):
        assert _equal(one, other) is (nth == at)
    for value in values[:-1]:
        assert _equal(value, deepcopy(value))


def test_values_that_change_between_tries_do_not_tell_them_apart():
    result = result_of([A, A])
    result._calls = [
        Call(COPY, ("same", nth), {"key": "same", "nth": nth}) for nth in range(2)
    ]
    start = _Start(0, FULL, _tries(result, 0, 1))
    line = result._code[1]
    for first, key, nth in product(("same", "other"), ("same", "other"), range(4)):
        call = Call(COPY, (first, nth), {"key": key, "nth": nth}, _lines=line)
        assert _is_try(result, start, call) is (first == key == "same")


def test_code_that_never_gives_up_is_let_through_after_100_tries_of_each_call():
    tries = _tries(result_of([A, A]), 0, 1)
    for at, way, again in product(range(3), WAYS, (None, tries)):
        alone = _Start(at, way, again)
        assert alone.most == 100
        for every in range(1, 5):
            assert replace(alone, every=every).most == sum([alone.most] * every)


def test_a_call_meets_the_failure_planned_for_it_and_its_tries_do_until_there_are_many():
    call = Call(COPY, (), {}, _ways=[FULL])
    for tried, let_through, known in product(
        (0, 1, _MOST_TRIES - 1, _MOST_TRIES), ([], [0]), (True, False)
    ):
        for at in range(4):
            result = result_of([A] * at)
            tries = _tries(result_of([A, A]), 0, 1)
            start = _Start(0, FULL, replace(tries, at=2))
            result._starts = [start]
            result._planned = {0: (COPY, None), 2: (COPY, None)}
            result._tried[0] = tried
            result._let_through = list(let_through)

            met, through = _meets(result, call, [start] if known else [])

            if at in (0, 2):
                assert (met, through) == (start, [])
            elif at == 1 or not known:
                assert (met, through) == (None, [])
            elif tried < _MOST_TRIES:
                assert (met, through) == (start, [])
            else:
                assert met is None
                assert [*let_through, *through] == [0]
            # Nothing is changed by asking.
            assert (result._tried[0], result._let_through) == (tried, let_through)


def test_no_call_meets_a_failure_that_is_not_for_it():
    for patch, ways, at in product((COPY, RUN), ([], [FULL], [GONE], WAYS), range(3)):
        result = result_of([A] * at)
        starts = [_Start(1, FULL), _Start(2, GONE)]
        result._starts = starts
        result._planned = {1: (COPY, None), 2: (COPY, None)}
        met, _ = _meets(result, Call(patch, (), {}, _ways=ways), [])

        meant = {1: starts[0], 2: starts[1]}.get(at)
        if patch is COPY and meant is not None and meant.failure in ways:
            assert met is meant
        else:
            assert met is None


def test_calls_are_made_at_one_place_where_the_function_and_the_lines_are_the_same():
    result = result_of([A, A2, B, A])
    for one, other in combinations(range(4), 2):
        same = _made_at(result, one) == _made_at(result, other)
        assert same is ((one, other) == (0, 3))


def test_a_run_without_its_contents_plans_the_same_runs():
    for made in ROWS[1:]:
        for at in range(len(made)):
            result = result_of(made, {at: FULL})
            result._starts = [_Start(at, FULL)]
            result._waits = {at: "await"}
            result.return_value = "large"

            kept = _without_contents(result)

            assert kept.return_value is None
            assert all((c.args, c.kwargs) == ((), {}) for c in kept._calls)
            assert (kept._starts, kept._waits) == (result._starts, result._waits)
            assert len(kept._calls) == len(made)
            assert _Plan(kept, at, result._starts).differs(result) is None
            assert _brought_about(kept, result, at) == []
            # What it is made from keeps its own.
            assert [call.args for call in result._calls] == [
                (nth,) for nth in range(len(made))
            ]
