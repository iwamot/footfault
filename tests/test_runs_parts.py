"""The parts of `_runs` that build what they return, each on its own."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Generator, Hashable, Sequence
from dataclasses import fields
from itertools import combinations, product
from pathlib import Path
from types import FrameType, FunctionType, SimpleNamespace, coroutine

import pytest

from footfault import Call, Failure, Patch, Result
from footfault._plans_logic import (
    _MOST_TRIES,
    _how_often,
    _key,
    _left_over,
    _more_of,
    _most_of_each_way,
    _named_call,
    _named_run,
    _Plan,
    _Start,
    _Tries,
)
from footfault._runs import (
    _MISSING,
    _call,
    _Either,
    _function_of,
    _is_exception_class,
    _is_footfaults,
    _Place,
    _refuse_no_dict,
    _refuse_no_list,
    _shown,
)
from footfault._telling_logic import (
    _ARGUMENT,
    _RESULT,
    _Brief,
    _brief,
    ending,
)


class Store:
    def __init__(self) -> None:
        self.own = lambda: None

    def get(self) -> None: ...

    @classmethod
    def of_class(cls) -> None: ...

    @staticmethod
    def static() -> None: ...

    @property
    def refusing(self) -> object:
        raise AttributeError


class Slotted:
    __slots__ = ("slot",)

    def __init__(self) -> None:
        self.slot = len

    def get(self) -> None: ...


GIVEN = Failure(OSError("full"))
OTHER = Failure(1, label="one")
COPY = Patch(shutil.copy, failures=[GIVEN, OTHER])
RUN = Patch(subprocess.run, failures=[GIVEN])

# What values of every kind are, short and long.
VALUES: list[object] = [
    *(None, 1, "a", b"a", [], (1,), {"a": 1}, {1}, len, Store, Store(), object()),
    *("a" * 500, b"a" * 5000, 10**400, list(range(99)), [["a" * 99] * 9] * 9),
    *(dict.fromkeys(range(9), "b" * 99), Path("a/" * 300), bytearray(5000)),
    *(OSError("c" * 500), Store().get, SimpleNamespace(a="d" * 500, b=object())),
]


@pytest.mark.parametrize("by", [_ARGUMENT, _RESULT])
@pytest.mark.parametrize("value", VALUES, ids=lambda value: type(value).__name__)
def test_a_brief_repr_is_short_and_tells_no_address(value: object, by: _Brief):
    said = _brief(value, by)

    assert 0 < len(said) <= 2 * by.most
    assert " at 0x" not in said
    if len(repr(value)) <= by.most and " at 0x" not in repr(value):
        assert said == repr(value)


@pytest.mark.parametrize("label", ["", "full", "a\nb"])
@pytest.mark.parametrize("effect", [OSError, OSError("x"), None, len])
def test_a_failure_with_a_label_is_named_by_it(effect: object, label: str):
    assert str(Failure(effect, label=label)) == label


def test_only_a_class_of_exceptions_is_one():
    kinds = [OSError, BaseException, KeyboardInterrupt, ExceptionGroup, GeneratorExit]
    assert all(map(_is_exception_class, kinds))
    made = [OSError(), BaseException(), ExceptionGroup("", [OSError()])]
    others = [*made, *VALUES, int, type, list[int]]
    assert not any(map(_is_exception_class, others))


def test_a_patch_chooses_once_a_failure_has_a_when():
    always = Failure(OSError)
    at_times = Failure(OSError, when=lambda: False)
    for size in range(4):
        for failures in product([always, at_times], repeat=size):
            patch = Patch(len, failures=failures)
            assert patch._chooses is (at_times in failures)


ARGUMENTS: list[tuple[object, ...]] = [(), ("a", "b"), ("c" * 500,)]


def calls() -> list[Call]:
    return [
        Call(patch, args, {"key": len(args)}, step, failure)
        for patch in (COPY, RUN)
        for args in ARGUMENTS
        for step in (None, 0, 1)
        for failure in (None, GIVEN, OTHER)
    ]


def test_the_repr_of_a_call_tells_the_call_and_what_it_met():
    for call in calls():
        said = repr(call)
        assert said.startswith(f"<Call to {call}")
        assert ("failing with" in said) is (call.failure is not None)
        assert call.failure is None or said.endswith(f" {call.failure}>")


def test_a_call_is_named_and_compared_by_its_function_and_step_alone():
    for one, other in combinations(calls(), 2):
        same = one._patch is other._patch and one._step == other._step
        assert (_named_call(one) == _named_call(other)) is same
        assert (_key(one) == _key(other)) is same
    assert _named_call(Call(COPY, (1,), {})) == "shutil.copy"
    assert _named_call(Call(COPY, (1,), {}, 2)) == "shutil.copy step 2"


@pytest.mark.parametrize("value", VALUES, ids=lambda value: type(value).__name__)
def test_the_end_of_a_run_is_what_it_raised_or_else_returned(value: object):
    result = Result(return_value=value)
    assert ending(result) == f"the target returned {_brief(value, _RESULT)}"

    for raised in (OSError("full"), SystemExit(1), ValueError("a" * 500)):
        result._raised = raised
        assert ending(result) == f"the target raised {_brief(raised, _RESULT)}"


def test_how_often_a_call_failed_tells_of_the_tries_and_of_an_end_to_them():
    tries = _Tries(1, (), (), (), alike=True)
    for at, let_through, again in product(range(3), [[], [0], [1, 2]], [None, tries]):
        result = Result()
        result._let_through = let_through
        for every in (0, 1, 3):
            start = _Start(at, GIVEN, again, every)
            said = _how_often(result, start)

            if again is None and not every:
                assert said == ""
                continue
            assert ("let through" in said) is (at in let_through)
            if at in let_through:
                assert str(_MOST_TRIES * max(every, 1)) in said
            if not every:
                assert "tries" in said or "every try" in said


def test_a_start_fails_its_call_and_the_first_try_after_it():
    for at, again in product(range(3), [None, 3, 4]):
        tries = None if again is None else _Tries(again, (), (), (), alike=True)
        planned = _Start(at, GIVEN, tries).planned
        assert planned == ((at,) if again is None else (at, again))


def test_a_run_is_named_by_each_call_it_failed_in_order():
    made = calls()[:3]
    tries = _Tries(1, (), (), (), alike=True)
    ways = [
        _Start(at, failure, again, every)
        for at, failure in product((0, 2, 3), (GIVEN, OTHER))
        for again, every in ((None, 0), (tries, 0), (None, 2))
    ]
    for size in range(3):
        for starts in product(ways, repeat=size):
            result = Result(_calls=made)
            result._starts = list(starts)
            # The run ended before it made a call at 3.
            failed = [start for start in starts if start.at < len(made)]
            for said, named in (
                (_named_run(result), _named_call),
                (_named_run(result, str), str),
                (str(result), str),
            ):
                if not failed:
                    assert said == "no call failing"
                    continue
                parts = said.split(", then ")
                assert len(parts) == len(failed)
                for part, start in zip(parts, failed, strict=True):
                    assert part.startswith(
                        f"call #{start.at} to {named(made[start.at])}"
                    )
                    assert f" failing with {start.failure}" in part
                    assert part.endswith(_how_often(result, start))
                    assert ("every one after" in part) is bool(start.every)


def test_a_run_strays_at_the_first_call_that_is_not_the_one_planned():
    def made(names: Sequence[tuple[Patch, int | None]]) -> list[Call]:
        return [Call(each, (), {}, step, _ways=[GIVEN]) for each, step in names]

    kinds = [(COPY, None), (COPY, 0), (RUN, None)]
    runs = [names for size in range(4) for names in product(kinds, repeat=size)]
    for planned, names in product(runs, runs):
        for at in range(len(planned)):
            from_run = Result[object](_calls=made(planned))
            said = _Plan(from_run, at, [_Start(at, GIVEN)]).differs(
                Result(_calls=made(names))
            )
            strayed = [
                n for n in range(at + 1) if n >= len(names) or names[n] != planned[n]
            ]
            if not strayed:
                assert said is None
                continue
            first = strayed[0]
            assert said is not None
            assert said.startswith(f"Call #{first} was to ")
            assert (f"ended after {first} calls" in said) is (first == len(names))


def test_a_run_strays_where_its_failure_does_not_hold_for_the_call_it_is_to_fail():
    for size in range(1, 4):
        for ways in product([[GIVEN], [OTHER], [GIVEN, OTHER], []], repeat=size):
            from_run = Result[object](
                _calls=[Call(COPY, (), {}, _ways=[GIVEN]) for _ in ways]
            )
            result = Result[object](_calls=[Call(COPY, (), {}, _ways=w) for w in ways])
            for at in range(size):
                said = _Plan(from_run, at, [_Start(at, GIVEN)]).differs(result)
                assert (said is None) is (GIVEN in ways[at])
                assert said is None or "its arguments were others" in said


def test_a_run_that_strays_to_another_of_the_same_name_is_told_so():
    one, other = (Patch(shutil.copy, failures=[GIVEN]) for _ in range(2))
    for planned, met in product([one, other], repeat=2):
        from_run = Result[object](_calls=[Call(planned, (), {}, _ways=[GIVEN])])
        result = Result[object](_calls=[Call(met, (), {}, _ways=[GIVEN])])
        said = _Plan(from_run, 0, [_Start(0, GIVEN)]).differs(result)
        assert (said is None) is (planned is met)
        assert said is None or "another function named" in said


@coroutine
def _echoing(seen: list[object]) -> Generator[int, object, str]:
    """Gives how much it was sent until it is sent "end"."""
    try:
        while True:
            sent = yield len(seen)
            seen.append(sent)
            if sent == "end":
                return "ended"
    finally:
        seen.append("closed")


@pytest.mark.parametrize("by", ["send", "await"])
def test_what_fails_as_it_is_awaited_is_what_it_was_given_to_await(by: str):
    async def failing(seen: list[object]) -> str:
        return await _echoing(seen)

    for size in range(4):
        for sent in product([None, 1, "a"], repeat=size):
            seen: list[object] = []
            either = _Either(lambda: None, failing(seen))
            going = either if by == "send" else either.__await__()

            assert going.send(None) == 0
            for nth, each in enumerate(sent):
                assert going.send(each) == nth + 1
            with pytest.raises(StopIteration) as ended:
                going.send("end")

            assert ended.value.value == "ended"
            assert seen == [*sent, "end", "closed"]


def test_what_is_closed_closes_what_it_was_given_to_await():
    for started in (False, True):
        seen: list[object] = []

        async def failing(seen: list[object] = seen) -> str:
            return await _echoing(seen)

        either = _Either(lambda: None, failing())
        if started:
            either.send(None)
        either.close()
        either.close()
        assert seen == ["closed"] * started
        with pytest.raises(RuntimeError):
            either.send(None)


@pytest.mark.parametrize("value", [*VALUES, range(3), {}.keys(), iter([])])
def test_arguments_are_taken_as_given_or_refused_with_what_they_are(value: object):
    for refuse, taken in (
        (_refuse_no_list, isinstance(value, list | tuple | range)),
        (_refuse_no_dict, isinstance(value, dict)),
    ):
        if taken:
            assert refuse(value) is value
            continue
        with pytest.raises(TypeError) as refused:
            refuse(value)
        assert str(refused.value).endswith(f" and not {_brief(value)}.")


def test_the_plans_kept_are_the_first_to_fail_a_call_in_each_way():
    ways = [Failure(kind) for kind in (OSError, ValueError, KeyError)]
    happy = Result(_calls=[Call(COPY, (), {}, _ways=ways) for _ in range(3)])
    every = [_Plan(happy, at, [_Start(at, way)]) for at, way in product(range(3), ways)]
    for size in range(5):
        for plans in combinations(every, size):
            kept = _most_of_each_way(plans)

            assert _most_of_each_way(plans[::-1]) == kept
            assert all(plan in plans for plan in kept)
            failures = [plan.failure for plan in kept]
            assert len(set(failures)) == len(failures)
            assert set(failures) == {plan.failure for plan in plans}
            for plan in plans:
                nth = failures.index(plan.failure)
                assert kept[nth].at <= plan.at
            places = [(plan.at, ways.index(plan.failure)) for plan in kept]
            assert places == sorted(places)


def functions() -> list[object]:
    store = Store()
    return [
        *(Store.get, store.get, vars(Store)["get"]),
        *(Store.of_class, store.of_class, vars(Store)["of_class"]),
        *(Store.static, store.static, vars(Store)["static"]),
    ]


def test_every_way_to_reach_a_method_has_its_one_function():
    found = [_function_of(each) for each in functions()]
    names = ["get"] * 3 + ["of_class"] * 3 + ["static"] * 3
    assert [getattr(each, "__name__", None) for each in found] == names
    assert len(set(map(id, found))) == 3
    for each in (*found, len, Store, None):
        assert _function_of(each) is each


@pytest.mark.parametrize("raised", [None, OSError("full")])
def test_a_shown_result_tells_the_same_and_has_calls_of_its_own(
    raised: OSError | None,
):
    result = Result(_failed_at=0, _calls=calls()[:4], return_value=[1])
    result._starts = [_Start(0, GIVEN)]
    result._let_through = [0]
    result._raised = raised
    result._patches = [COPY]
    before = list(result._calls)

    shown = _shown(result)

    assert (str(shown), ending(shown)) == (str(result), ending(result))
    assert shown == result
    assert shown.return_value is result.return_value
    for name in ("_patches", "_led_to", "_outside", "_starts", "_let_through"):
        assert name in {field.name for field in fields(Result)}
        assert getattr(shown, name) is getattr(result, name)
    shown._calls.clear()
    assert result._calls == before


def sequences(most: int) -> list[str]:
    return [
        "".join(each) for size in range(most) for each in product("ab", repeat=size)
    ]


def is_within(part: Sequence[Hashable], whole: Sequence[Hashable]) -> bool:
    rest = iter(whole)
    return all(each in rest for each in part)


def test_as_few_calls_as_can_be_are_left_over_from_those_in_order():
    for expected, after in product([*sequences(5), "cab", "acb"], repeat=2):
        over = _left_over(expected, after)

        assert over == sorted(set(over))
        matched = [call for at, call in enumerate(after) if at not in over]
        assert is_within(matched, expected)
        for more in combinations(after, len(matched) + 1):
            assert not is_within(more, expected)


def test_of_calls_alike_the_earlier_are_left_over_from_those_in_order():
    for before, extra in product(range(4), repeat=2):
        assert _left_over("a" * before, "a" * (before + extra)) == list(range(extra))


def test_calls_there_are_more_of_are_left_over_in_any_order():
    for expected, after in product([*sequences(5), "cab", "acb"], repeat=2):
        over = _more_of(expected, after)

        assert over == sorted(set(over))
        assert _more_of(expected[::-1], after) == over
        for kind in "abc":
            ats = [at for at, call in enumerate(after) if call == kind]
            left = [at for at in over if after[at] == kind]
            assert len(left) == max(len(ats) - expected.count(kind), 0)
            assert left == ats[: len(left)]


PLACES: list[tuple[object, list[str]]] = [
    (Store(), ["own", "get", "of_class", "static"]),
    (Store, ["get", "of_class", "static"]),
    (Slotted(), ["slot", "get"]),
    (os, ["getcwd", "fspath", "walk"]),
    ([], ["append", "pop"]),
]


@pytest.mark.parametrize(("owner", "names"), PLACES)
def test_a_place_holds_the_call_that_is_there_and_no_other(
    owner: object, names: list[str]
):
    for name in names:
        place = _Place(owner, name)
        for other in names:
            call = getattr(owner, other)
            # A class holds the function that it binds to what it is got from.
            if isinstance(owner, type):
                call = _function_of(call)
            assert place.holds(call) is (name == other)
        assert not place.holds(None)


@pytest.mark.parametrize(("owner", "names"), PLACES)
def test_a_place_gives_what_the_code_gets_there_if_anything(
    owner: object, names: list[str]
):
    for name in names:
        assert _Place(owner, name)._gives() == getattr(owner, name)
    assert _Place(owner, "missing")._gives() is _MISSING
    assert _Place(Store(), "refusing")._gives() is _MISSING


def test_a_refusal_names_what_to_give_instead_where_there_is_something():
    for owner, kind in (([], "list"), (list, "list"), (1, "int"), (len, "builtin")):
        said = _Place(owner, "call")._refused()
        assert f"change {kind}" in said
        assert "a subclass" in said
    for owner in (Store(), Slotted()):
        assert f"Give `{type(owner).__name__}.get` instead" in (
            _Place(owner, "get")._refused()
        )
        assert _Place(type(owner), "get")._refused() == ""


@pytest.mark.parametrize("given", [len, Store().get, lambda: None, Store])
def test_a_call_is_taken_for_one_as_it_is(given: Callable[..., object]):
    assert _call(given) is given


def test_a_frame_is_footfaults_by_the_package_its_code_is_in():
    for package, own in {
        "footfault": True,
        "footfault.more": False,
        "": False,
        None: False,
    }.items():
        code = (lambda: sys._getframe()).__code__
        frame = FunctionType(code, {"__package__": package, "sys": sys})()
        assert isinstance(frame, FrameType)
        assert _is_footfaults(frame) is own
    assert not _is_footfaults(sys._getframe())
