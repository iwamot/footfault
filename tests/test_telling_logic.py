"""The lines of text that tell of a run, from what was found out about it by hand."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from itertools import combinations, product
from pathlib import Path
from typing import get_args

from footfault import Call, Failure, Patch, Result
from footfault._outside import Made, Step
from footfault._plans_logic import _Start
from footfault._telling_logic import (
    _LOG_LINES,
    _broken_at,
    _comes_along,
    _fitting,
    _from,
    _is_made_for_python,
    _listed,
    _logged,
    _missed,
    _named_beyond,
    _no_when_held,
    _none_called,
    _number_of,
    _places,
    _story,
    _tried,
    _Whose,
)

FULL = Failure(OSError, label="full")
COPY = Patch(shutil.copy, failures=[FULL])
RUN = Patch(subprocess.run, failures=[FULL])
ANSWERS = Patch(shutil.move)
HERE = Path("/work")
WHOSE: tuple[_Whose, ...] = get_args(_Whose)


def test_as_many_arguments_are_shown_as_fit_and_at_least_the_first():
    for size in range(5):
        for lengths in product([1, 38, 39, 40, 200], repeat=size):
            said = [str(nth) * length for nth, length in enumerate(lengths)]
            shown = _fitting(said)

            whole = ", ".join(said)
            if shown == whole:
                assert size < 2 or len(whole) <= 78
                continue
            parts = shown.split(", ")
            assert parts[-1] == "..."
            assert parts[:-1] == said[: len(parts) - 1] != []
            # One more would not have fitted.
            assert len(", ".join(said[: len(parts)])) > 78
            assert len(parts) == 2 or len(", ".join(parts[:-1])) <= 78


def test_a_file_is_named_from_where_the_test_is_only_when_it_is_in_there():
    for here, inner in product([None, HERE, Path("/")], ["a.py", "b/a.py"]):
        file = f"/work/{inner}"
        named = _from(file, here)
        assert (here or Path()) / named == Path(file)
        assert named.is_absolute() is (here is None)
    for file in ("/other/a.py", "/works/a.py", "<string>"):
        assert str(_from(file, HERE)) == file


def test_the_nearest_lines_of_the_code_are_told_or_else_those_of_a_library():
    for size in range(5):
        for kinds in product(WHOSE, repeat=size):
            files = [f"/work/{nth}.py" for nth in range(size)]
            lines = [(file, nth, "main") for nth, file in enumerate(files)]
            whose = dict(zip(files, kinds, strict=True))
            for most in (1, 3):
                found = _places(lines, whose, HERE, most)

                wanted = "code" if "code" in kinds else "library"
                of_it = [nth for nth, kind in enumerate(kinds) if kind == wanted]
                assert found == [f"{nth}.py:{nth} in main" for nth in of_it[:most]]


def made(number: int, failed: Sequence[int] = ()) -> Result[object]:
    result = Result[object](
        _calls=[
            Call(COPY, (nth,), {}, None, FULL if nth in failed else None, [FULL])
            for nth in range(number)
        ]
    )
    result._starts = [_Start(at, FULL) for at in failed]
    result._patches = [COPY, RUN]
    return result


def test_what_led_to_each_failure_and_what_followed_is_told_in_order():
    for number in range(12):
        # A run can end before the call it is to fail.
        for failed in [
            *([], [number]),
            *combinations(range(number), 1),
            *combinations(range(number), 2),
        ]:
            result = made(number, failed)
            places = {at: [f"a.py:{at}", f"b.py:{at}"][: at % 3] for at in failed}
            lines = list(_story(result, places))

            met = [at for at in failed if at < number]
            for at in met:
                said = [f"call #{at} was made at a.py:{at}", f"    from b.py:{at}"]
                assert [line for line in said if line in lines] == said[: at % 3]
            assert all("was made at" in line for line in lines if "call #" in line)
            after = [line for line in lines if line.startswith("after that: ")]
            if not met:
                assert lines == []
                continue
            assert lines[-1] == after[-1]
            for at, until in zip(met, [*met[1:], number], strict=True):
                later = [str(call) for call in result._calls[at + 1 : until]]
                told = ", ".join(later)
                if len(later) > 6:
                    left_out = f"{len(later) - 5} more"
                    told = ", ".join([*later[:3], left_out, *later[-2:]])
                if later or until == number:
                    assert f"after that: {told or 'no more calls'}" in after


def test_a_failed_call_that_followed_is_told_to_have_failed():
    for failed in combinations(range(4), 2):
        result = made(4, failed)
        # The second is a try of the first, which is not told on its own.
        result._starts = result._starts[:1]
        (line,) = _story(result, {})
        for nth, call in enumerate(result._calls):
            assert (f"{call} (failed)" in line) is (nth == failed[1])
            assert (str(call) in line) is (nth > failed[0])


def test_every_call_and_every_patch_is_listed():
    for size in range(4):
        for patches in product([COPY, RUN], repeat=size):
            for ways, place in product(([], [FULL]), (None, "a.py:1 in main")):
                result = Result[object](
                    _calls=[Call(each, (), {}, _ways=ways) for each in patches]
                )
                result._patches = [COPY, RUN]
                for beyond in ([], ["os.remove"], ["os.remove", "open"]):
                    lines = list(_listed(result, [place] * size, beyond))

                    for nth, (each, line) in enumerate(
                        zip(patches, lines, strict=False)
                    ):
                        assert line.startswith(f"call #{nth} to {each}()")
                        assert (place is not None) is (" at a.py:1 in main" in line)
                        assert line.endswith("(has no failure)") is (not ways)
                    left = lines[size:]
                    missed = [str(p) for p in (COPY, RUN) if p not in patches]
                    if missed:
                        assert left.pop(0) == f"not called: {', '.join(missed)}"
                    assert left == [f"not patched: {each}" for each in beyond]


CODE = test_every_call_and_every_patch_is_listed.__code__
OF_THE_CODE = Step("/work/a.py", 1, CODE, "a")
MODULES = {
    "footfault._runs": True,
    "footfault": False,
    "linecache": True,
    "traceback": True,
    "coverage.data": True,
    "coverage": False,
    "coverages.data": False,
    "json": False,
}


def test_what_python_does_for_itself_is_told_from_what_the_code_does():
    steps = {Step("/x.py", 1, CODE, name): own for name, own in MODULES.items()}
    steps[Step("<frozen importlib._bootstrap>", 1, CODE, "x")] = True
    steps[Step("<frozen os>", 1, CODE, "os")] = False
    for one, other in product(steps, repeat=2):
        assert _is_made_for_python((one, other)) is (steps[one] or steps[other])
    assert not _is_made_for_python(())


def test_only_devices_and_what_is_not_of_the_code_come_along():
    system = ["/etc/hosts", "/proc/1/stat", "/sys/a", "/usr/share/zoneinfo/UTC"]
    for only_reads, whose in product([True, False], WHOSE):
        assert _comes_along(only_reads, "/dev/null", whose)
        for path in system:
            assert _comes_along(only_reads, path, whose) is only_reads
        for path in ("/work/etc/hosts", "/etcetera", "/device"):
            own = whose == "code"
            assert _comes_along(only_reads, path, whose) is (only_reads and not own)


def test_an_outside_call_is_told_by_the_nearest_line_that_may_have_made_it():
    for size in range(4):
        for kinds in product(WHOSE, repeat=size):
            steps = tuple(
                Step(f"/work/{nth}.py", nth, CODE, "m") for nth in range(size)
            )
            whose = {s.file: kind for s, kind in zip(steps, kinds, strict=True)}
            for apart, given in product([True, False], repeat=2):
                calls = {steps: Made("os.remove", "a.txt")}
                found = _named_beyond(
                    calls, {steps} if apart else set(), whose, HERE, given=given
                )

                allowed = ["code"] if apart else ["code", "library"]
                wanted = next((kind for kind in allowed if kind in kinds), None)
                if wanted is None:
                    assert found == []
                    continue
                at = kinds.index(wanted)
                (line,) = found
                assert line.endswith(f" at {at}.py:{at} in {CODE.co_name}")
                assert ("('a.txt')" in line) is given
                # A file by its number was opened by its name before.
                by_number = {steps: Made("os.truncate", 3)}
                assert not _named_beyond(by_number, set(), whose, HERE, given=given)


def test_outside_calls_made_alike_are_told_once_with_what_the_first_was_for():
    files = ["a.txt", "b.txt"]
    for size in range(1, 4):
        for chosen in product(product([1, 2], files), repeat=size):
            calls: dict[tuple[Step, ...], Made] = {
                (
                    Step("/work/a.py", line, CODE, "a"),
                    # What led there differs.
                    Step("/work/b.py", nth, CODE, "b"),
                ): Made("os.remove", file)
                for nth, (line, file) in enumerate(chosen)
            }
            whose: dict[str, _Whose] = {"/work/a.py": "code", "/work/b.py": "code"}
            found = _named_beyond(calls, set(), whose, HERE, given=True)

            firsts = {}
            for line, file in chosen:
                firsts.setdefault(line, file)
            assert len(found) == len(firsts)
            for said, (line, file) in zip(found, firsts.items(), strict=True):
                assert f"('{file}') at a.py:{line} " in said


ALL = [COPY, RUN, ANSWERS]
SOME = [list(some) for size in range(4) for some in combinations(ALL, size)]


def test_a_run_with_nothing_to_fail_is_told_by_the_patches_it_did_not_call():
    for patches, called in product(SOME, SOME):
        result = Result[object](
            _calls=[Call(each, (), {}) for each in called if each in patches]
        )
        missed = _missed(result, patches)

        can_fail = [each for each in patches if each.failures]
        if not patches:
            assert missed == []
        elif not result._calls:
            assert missed == patches
        elif set(called) & set(can_fail or patches):
            assert missed is None
        else:
            assert missed == can_fail


def test_no_when_held_only_where_a_call_that_can_fail_met_none():
    for patches in SOME:
        for size in range(3):
            for calls in product(product(patches, [True, False]), repeat=size):
                result = Result[object](
                    _calls=[
                        Call(each, (), {}, _ways=[FULL] if held else [])
                        for each, held in calls
                    ]
                )
                none_held = not any(held for _, held in calls)
                can_fail = any(each.failures for each, _ in calls)
                assert _no_when_held(result, patches) is (can_fail and none_held)


def test_a_run_that_called_none_is_told_what_it_missed_why_and_what_it_called():
    for missed, beyond in product(SOME, ([], ["open"], ["open", "os.remove"])):
        said = _none_called(missed, " Because.", beyond)

        first, *listed = said.split("\n")
        assert listed == [f"  {each}" for each in beyond]
        assert first.endswith("It called these:") is bool(beyond)
        assert (" Because." in first) is bool(missed)
        assert all((str(each) in first) is (each in missed) for each in ALL)


def test_what_was_tried_is_told_by_number_with_a_few_of_what_was_not_patched():
    names = ["a", "b", "c", "d", "e"]
    for runs, size, more in product((1, 2, 30), range(3), range(6)):
        failed = {name: nth for nth, name in enumerate(names[:size])}
        beyond = dict.fromkeys(names[:more])
        said, _, left = _tried(runs, failed, beyond).partition("; not patched: ")

        number, _, failing = said.partition(", failing ")
        assert number == _number_of(runs)
        parts = [f"{name} x{times}" for name, times in failed.items()]
        assert failing.split(", ") == (parts or ["nothing"])
        told = left.split(", ") if left else []
        assert told[:3] == names[: min(more, 3)]
        assert told[3:] == ([f"{more - 3} more"] if more > 3 else [])


def test_runs_are_counted_in_words_that_agree():
    for runs in range(200):
        number, word = _number_of(runs).split()
        assert int(number) == runs
        assert word == ("run" if runs == 1 else "runs")


def test_the_last_lines_of_a_log_are_told_with_how_many_there_were_before():
    assert _logged([]) == []
    for size in range(1, _LOG_LINES + 5):
        first, *told = _logged([str(nth) for nth in range(size)])

        assert first == "the run logged:"
        left_out = max(size - _LOG_LINES, 0)
        if left_out:
            assert told.pop(0) == f"    ({left_out} lines before these)"
        assert told == [f"    {nth}" for nth in range(left_out, size)]


def test_the_line_an_assertion_broke_at_is_told_with_its_source_if_there_is_any():
    for file, here, line in product(["/work/a.py", "/b/a.py"], [None, HERE], [1, None]):
        place = f"broken at {_from(file, here)}:{line}"
        assert _broken_at(file, line, "assert x", here) == f"{place}: assert x"
        for source in (None, ""):
            assert _broken_at(file, line, source, here) == place
