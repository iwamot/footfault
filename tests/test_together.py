"""How calls to one patch that have nothing to do with each other all fail."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from footfault import Failure, Patch, run


class Refused(Exception):
    pass


class Stopped(Exception):
    pass


REFUSED = Failure(Refused)
TIMED_OUT = Failure(TimeoutError)
STORES = ("a", "b", "c")


def service() -> SimpleNamespace:
    return SimpleNamespace(search=lambda name: name, note=lambda: None)


def failed(
    target: Callable[[], object],
    api: SimpleNamespace,
    failures: list[Failure],
    *others: str,
) -> list[list[tuple[object, ...]]]:
    """What each run failed, in order: the arguments of the calls to `search`,
    with which of the failures they met, and the names of the others."""
    patches = [
        Patch(api.search, failures=failures),
        *(Patch(getattr(api, name), failures=[REFUSED]) for name in others),
    ]
    return [
        [
            (*call.args, failures.index(call.failure))
            if call.function is api.search and call.failure is not None
            else (str(call).partition(".")[2].partition("(")[0],)
            for call in result.failed_calls()
        ]
        for result in run(target, patches)
    ]


def each_alone(*kinds: int) -> list[list[tuple[object, ...]]]:
    alone: list[list[tuple[object, ...]]] = [[]]
    alone += [[(name, kind)] for name in STORES for kind in kinds]
    return alone


def every_one(kind: int) -> list[tuple[object, ...]]:
    return [(name, kind) for name in STORES]


def test_calls_that_go_on_after_a_failure_all_fail_in_every_way_where_that_is_new():
    api = service()

    def target() -> str:
        found: list[str] = []
        for name in STORES:
            with contextlib.suppress(Refused, TimeoutError):
                found.append(api.search(name))
        if not found:
            return "failed"
        return "found"

    assert failed(target, api, [REFUSED, TIMED_OUT]) == [
        *each_alone(0, 1),
        every_one(0),
        every_one(1),
    ]


def test_calls_whose_failing_together_is_nothing_new_all_fail_in_one_way():
    api = service()

    def target() -> None:
        for name in STORES:
            with contextlib.suppress(Refused, TimeoutError):
                api.search(name)

    assert failed(target, api, [REFUSED, TIMED_OUT]) == [
        *each_alone(0, 1),
        every_one(0),
    ]


def test_calls_that_the_first_failure_keeps_from_being_made_do_not_fail_together():
    api = service()

    def target() -> None:
        with contextlib.suppress(Refused):
            for name in STORES:
                api.search(name)

    assert failed(target, api, [REFUSED]) == each_alone(0)


def test_a_way_that_ends_the_calls_is_passed_over_for_one_that_does_not():
    api = service()

    def target() -> None:
        with contextlib.suppress(Refused):
            for name in STORES:
                with contextlib.suppress(TimeoutError):
                    api.search(name)

    assert failed(target, api, [REFUSED, TIMED_OUT]) == [
        *each_alone(0, 1),
        every_one(1),
    ]


def test_calls_after_one_the_code_cannot_do_without_fail_together():
    api = service()

    def target() -> str:
        try:
            api.search("a")
        except (Refused, TimeoutError):
            return "failed"
        found: list[str] = []
        for name in ("b", "c"):
            with contextlib.suppress(Refused, TimeoutError):
                found.append(api.search(name))
        if not found:
            return "alone"
        return "found"

    assert failed(target, api, [REFUSED, TIMED_OUT]) == [
        *each_alone(0, 1),
        every_one(0)[1:],
        every_one(1)[1:],
    ]


def test_each_way_fails_the_calls_from_the_first_that_the_code_goes_on_after_it():
    api = service()

    def target() -> str:
        found: list[str] = []
        for name in STORES:
            try:
                found.append(api.search(name))
            except TimeoutError:
                pass
            except Refused:
                if name == "a":
                    return "failed"
        if not found:
            return "nothing"
        return "found"

    # The way that fails the most of them comes first.
    assert failed(target, api, [REFUSED, TIMED_OUT]) == [
        *each_alone(0, 1),
        every_one(1),
        every_one(0)[1:],
    ]


def test_the_way_listed_first_comes_first_though_it_is_tried_again():
    api = service()

    def target() -> None:
        for name in STORES:
            for _ in range(2):
                try:
                    api.search(name)
                except Refused:
                    continue
                except TimeoutError:
                    pass
                break

    assert failed(target, api, [REFUSED, TIMED_OUT])[-1] == [
        (name, 0) for name in STORES for _ in range(2)
    ]


def test_the_last_call_alone_is_not_failed_again():
    api = service()

    def target() -> None:
        with contextlib.suppress(Refused):
            api.search("a")
            api.search("b")
            with contextlib.suppress(Refused):
                api.search("c")

    assert failed(target, api, [REFUSED]) == each_alone(0)


def test_calls_from_different_lines_fail_together():
    api = service()

    def target() -> None:
        with contextlib.suppress(Refused):
            api.search("a")
        with contextlib.suppress(Refused):
            api.search("b")
        with contextlib.suppress(Refused):
            api.search("c")

    assert failed(target, api, [REFUSED]) == [*each_alone(0), every_one(0)]


def test_calls_made_at_once_fail_together():
    async def search(name: str) -> str:
        await asyncio.sleep(0)
        return name

    api = SimpleNamespace(search=search)

    async def target() -> None:
        await asyncio.gather(*map(api.search, STORES), return_exceptions=True)

    assert failed(target, api, [REFUSED]) == [*each_alone(0), every_one(0)]


def test_calls_that_are_tried_again_fail_together_on_every_try():
    api = service()

    def target() -> None:
        for name in STORES:
            for _ in range(2):
                try:
                    api.search(name)
                except Refused:
                    continue
                break

    assert failed(target, api, [REFUSED]) == [
        *each_alone(0),
        *([(name, 0)] * 2 for name in STORES),
        [(name, 0) for name in STORES for _ in range(2)],
    ]


def test_a_retry_that_ends_the_calls_as_it_gives_up_is_not_run_again():
    api = service()

    def target() -> None:
        for name in STORES:
            for _ in range(2):
                try:
                    api.search(name)
                except Refused:
                    continue
                break
            else:
                return

    assert failed(target, api, [REFUSED]) == [
        *each_alone(0),
        *([(name, 0)] * 2 for name in STORES),
    ]


def test_what_the_code_does_once_all_have_failed_is_failed():
    api = service()

    def target() -> None:
        found: list[str] = []
        for name in STORES:
            with contextlib.suppress(Refused):
                found.append(api.search(name))
        if not found:
            with contextlib.suppress(Refused):
                api.note()

    assert failed(target, api, [REFUSED], "note") == [
        *each_alone(0),
        every_one(0),
        [*every_one(0), ("note",)],
    ]


def test_only_the_calls_a_failure_is_for_fail_together():
    api = service()
    of_two = Failure(Refused, when=lambda name: name != "b")

    def target() -> None:
        for name in STORES:
            with contextlib.suppress(Refused):
                api.search(name)

    assert failed(target, api, [of_two]) == [
        [],
        [("a", 0)],
        [("c", 0)],
        [("a", 0), ("c", 0)],
    ]


def test_calls_to_different_patches_do_not_fail_together():
    api = service()

    def target() -> None:
        with contextlib.suppress(Refused):
            api.search("a")
        with contextlib.suppress(Refused):
            api.note()

    assert failed(target, api, [REFUSED], "note") == [[], [("a", 0)], [("note",)]]


def test_more_calls_than_a_retry_has_tries_all_fail():
    api = service()

    def target() -> None:
        for name in range(250):
            with contextlib.suppress(Refused):
                api.search(name)

    assert failed(target, api, [REFUSED])[-1] == [(name, 0) for name in range(250)]


def test_code_that_never_gives_up_is_let_through_when_all_fail():
    api = service()

    def target() -> list[str]:
        waiting = list(STORES)
        while waiting:
            name = waiting.pop(0)
            try:
                api.search(name)
            except Refused:
                waiting.append(name)
        return waiting

    *_, last = run(target, [Patch(api.search, failures=[REFUSED])])

    assert last.return_value == []
    assert str(last) == (
        "call #0 to SimpleNamespace.search('a') and every one after it failing with"
        " Refused(), and let through after 300 calls"
    )


def test_the_run_in_which_all_fail_says_so():
    api = service()

    def target() -> None:
        for name in STORES:
            with contextlib.suppress(Refused):
                api.search(name)

    *_, last = run(target, [Patch(api.search, failures=[REFUSED])])

    assert str(last) == (
        "call #0 to SimpleNamespace.search('a') and every one after it failing with"
        " Refused()"
    )
    assert last.failed_calls() == last.calls()
    assert last.failures() == [REFUSED] * len(STORES)


def test_what_escapes_only_when_all_fail_ends_the_runs_with_that_run_named():
    api = service()

    def target() -> None:
        failures = 0
        for name in STORES:
            try:
                api.search(name)
            except Refused:
                failures += 1
        if failures == len(STORES):
            raise Stopped

    with pytest.raises(Stopped) as told:
        list(run(target, [Patch(api.search, failures=[REFUSED])]))

    assert "and every one after it failing with" in "\n".join(told.value.__notes__)
