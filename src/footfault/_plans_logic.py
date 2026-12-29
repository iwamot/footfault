"""Which run to make next, from what the runs before it did, and which calls it
fails."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Generator, Hashable, Iterator, Sequence
from collections.abc import Set as AbstractSet
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from footfault._runs import Call, Failure, Patch, Result

# A file, a line of it, and the function the line is in.
_Line = tuple[str, int, str]
# How many tries of one call a run fails before it lets the next through. Code
# gives up long before, or never does, as when it polls until it is stopped.
_MOST_TRIES = 100


@dataclass(frozen=True)
class _Tries:
    """How the tries of a call are known, from the first two: by the lines of the
    code they are made from, and by the arguments those have in common."""

    # The first try after the one that failed first.
    at: int
    lines: tuple[_Line, ...]
    args: tuple[int, ...]
    kwargs: tuple[str, ...]
    # Whether the two were given the same arguments throughout. A call given them
    # as well is a try from any line, as the last one after a loop is. A call with
    # no arguments could be any other one, so its tries are known by their lines.
    alike: bool


@dataclass(frozen=True)
class _Start:
    """A call a run fails, and, with `tries`, fails again each time the code
    tries it again. With `every`, each later call to its patch fails too."""

    at: int
    failure: Failure
    tries: _Tries | None = None
    # How many calls from it on this can fail, of the run with nothing failing.
    every: int = 0

    @property
    def most(self) -> int:
        """How many calls it fails before it lets the code through."""
        return _MOST_TRIES * max(self.every, 1)

    @property
    def planned(self) -> tuple[int, ...]:
        """The positions of the calls it fails that the run it is planned from
        made."""
        return (self.at,) if self.tries is None else (self.at, self.tries.at)


@dataclass(frozen=True)
class _Plan:
    """A run to make: it fails the calls of `starts`, the last of which is call
    `at` of the run `from_run`."""

    from_run: Result[object]
    at: int
    starts: list[_Start]
    # Whether it fails a call that no new path led to, and the plans to fail that
    # call in its other ways, for when this one takes a new path.
    probe: bool = False
    left: tuple[_Plan, ...] = ()

    @property
    def failure(self) -> Failure:
        """What call `at` fails with."""
        return next(start.failure for start in self.starts if self.at in start.planned)

    def differs(self, result: Result[object]) -> str | None:
        """Say how `result` strayed from the plan, up to the call it fails."""
        meant = f"the run meant to fail it with {self.failure}"
        for at, call in enumerate(self.from_run._calls[: self.at + 1]):
            if at == len(result._calls):
                said = f"{meant} ended after {at} calls"
            elif _key(result._calls[at]) != _key(call):
                made = result._calls[at]
                alike = _named_call(made) == _named_call(call)
                other = " another function named" if alike else ""
                said = f"to{other} {_named_call(made)} in {meant}"
            elif at == self.at and self.failure not in result._calls[at]._ways:
                said = (
                    "its arguments were others, for which the `when` of the failure"
                    f" does not hold, in {meant}"
                )
            else:
                continue
            return (
                f"Call #{at} was to {_named_call(call)} in the run with"
                f" {_named_run(self.from_run)},"
                f" but {said}. Each run must make the same calls in the same"
                " order up to the call it fails: put back with `reset` what an"
                " earlier run left behind, and run work handed to threads one"
                " at a time."
            )
        return None


def _choose(happy: Result[object]) -> Generator[_Plan | None, Result[object]]:
    """The runs to make after `happy`, the one with nothing failing, each chosen by
    what those before it did: each is sent once it is made, for the next to be given.
    None comes after the last."""
    paths = set(happy._paths)
    reached = {_key(call) for call in happy._calls}
    # The runs failing one call come first, so an assertion that one failure breaks
    # is seen broken by that one alone.
    plans = deque(
        _Plan(happy, position, [_Start(position, failure)])
        for position, call in enumerate(happy._calls)
        for failure in call._ways
    )
    # These come last, when the runs before them have shown most of the paths: those
    # that fail the calls the code goes on to after a failure, by where the calls
    # that can meet it are; and what no new path led to.
    together: dict[tuple[int, ...], list[_Plan]] = {}
    probes: deque[_Plan] = deque()
    while plans or together or probes:
        if plans:
            plan = plans.popleft()
        elif together:
            first, *left = _most_of_each_way(together.pop(min(together)))
            plan = replace(first, left=tuple(left))
        else:
            plan = probes.popleft()
        result = yield plan
        new_path = not result._paths <= paths
        if new_path:
            plans.extend(plan.left)
        for following in _next_plans(plan, result, new_path, reached):
            (probes if following.probe else plans).append(following)
        for alike, every in _every(happy, plan, result):
            together.setdefault(alike, []).append(every)
        paths |= result._paths
        reached |= {_key(call) for call in result._calls}
        # What was in its calls can be large.
        del result
    yield None


def _every(
    happy: Result[object], plan: _Plan, result: Result[object]
) -> Iterator[tuple[tuple[int, ...], _Plan]]:
    """The run that fails the call `result` failed and every one to the patch after
    it, where the code went on to others it would have made anyway, with where all
    those alike are. Where it did not, failing them too changes nothing."""
    start = plan.starts[0]
    if len(plan.starts) > 1 or start.every:
        return

    def alike(calls: Sequence[Call]) -> list[int]:
        return [
            at
            for at, call in enumerate(calls)
            if _key(call) == _key(happy._calls[start.at])
            and start.failure in call._ways
        ]

    planned = alike(happy._calls)
    if planned[-1] == start.at:
        return
    brought_about = _brought_about(plan.from_run, result, plan.at)
    if start.tries is None and any(
        _made_at(result, at) == _made_at(result, start.at) for at in brought_about
    ):
        # The run in which every try fails tells whether it goes on.
        return
    if not any(
        at > plan.at and at not in brought_about and result._calls[at].failure is None
        for at in alike(result._calls)
    ):
        return
    every = sum(at >= start.at for at in planned)
    yield (
        tuple(planned),
        _Plan(happy, start.at, [replace(start, tries=None, every=every)]),
    )


def _most_of_each_way(plans: Sequence[_Plan]) -> list[_Plan]:
    """The plan that fails the most calls for each way they fail, those that fail
    more of them first, and of those that fail as many, the way listed first."""

    def order(plan: _Plan) -> tuple[int, int]:
        ways = plan.from_run._calls[plan.at]._ways
        return plan.at, ways.index(plan.failure)

    most: dict[int, _Plan] = {}
    for plan in sorted(plans, key=order):
        most.setdefault(id(plan.failure), plan)
    return list(most.values())


def _next_plans(
    plan: _Plan, result: Result[object], new_path: bool, reached: AbstractSet[object]
) -> Iterator[_Plan]:
    """The runs that fail what `result`, run as `plan` has it, did about what it
    failed. `reached` are the patches the runs before it called, which tell what
    is new where the code is installed as a library, whose paths are not followed."""
    found = [
        (at, result._calls[at])
        for at in _brought_about(plan.from_run, result, plan.at)
        # A try already fails, or was let through.
        if result._calls[at].failure is None
    ]
    if not found:
        return
    # The runs to come need to know which calls it made, and not what was in
    # them, which can be large.
    kept = _without_contents(result)
    tried: set[int] = set()
    for at, call in found:
        nth = next(
            (
                nth
                for nth, start in enumerate(plan.starts)
                if _made_at(result, start.at) == _made_at(result, at)
            ),
            None,
        )
        if nth is None:
            ways = [
                _Plan(kept, at, [*plan.starts, _Start(at, failure)])
                for failure in call._ways
            ]
            if new_path or _key(call) not in reached:
                yield from ways
            elif ways and len(plan.starts) == 1 and not plan.starts[0].every:
                # What failing it leads to can depend on what the code holds by
                # then, which no path has told yet.
                yield replace(ways[0], probe=True, left=tuple(ways[1:]))
            continue
        start = plan.starts[nth]
        fails_again = start.tries is not None or start.every
        if nth in tried or fails_again or start.failure not in call._ways:
            continue
        tried.add(nth)
        again = replace(start, tries=_tries(result, start.at, at))
        yield _Plan(kept, at, [*plan.starts[:nth], again, *plan.starts[nth + 1 :]])


def _made_at(result: Result[object], at: int) -> tuple[object, ...]:
    """What the tries of a call have in common: the patch, with the step of a
    stream, and the lines of the code that led to it."""
    return (*_key(result._calls[at]), result._code[at])


def _tries(result: Result[object], failed_at: int, at: int) -> _Tries:
    """How the tries of the call at `failed_at` are known, the first of which is the
    call `at`."""
    first, second = result._calls[failed_at], result._calls[at]
    args = tuple(
        nth
        for nth, (one, other) in enumerate(zip(first.args, second.args, strict=False))
        if _equal(one, other)
    )
    kwargs = tuple(
        name
        for name, value in second.kwargs.items()
        if name in first.kwargs and _equal(first.kwargs[name], value)
    )
    given = _given(first)
    alike = given == _given(second) == (len(args), set(kwargs)) and given != (0, set())
    return _Tries(at, result._code[at], args, kwargs, alike)


def _given(call: Call) -> tuple[int, set[str]]:
    return len(call.args), set(call.kwargs)


def _equal(one: object, other: object) -> bool:
    # What `==` gives can be other than a bool, as with an array, and one of
    # other sizes can raise.
    with suppress(Exception):
        return one is other or (one == other) is True
    return False


def _without_contents(result: Result[object]) -> Result[object]:
    kept = replace(
        result,
        _calls=[
            replace(call, args=(), kwargs={}, failure=None, _lines=())
            for call in result._calls
        ],
        return_value=None,
    )
    kept._code = result._code
    kept._waits = result._waits
    kept._starts = result._starts
    return kept


def _brought_about(
    before: Result[object], failed: Result[object], failed_at: int
) -> list[int]:
    """The positions of the calls in `failed` that failing the one at `failed_at`
    brought about: those `before`, the run it is planned from, did not make from
    the same lines of the code. The
    task that met the failure goes on in order; the others take turns with it
    that the failure changes, so theirs are only counted."""

    def kinds(
        result: Result[object], *, same_task: bool
    ) -> dict[int, tuple[object, ...]]:
        found: dict[int, tuple[object, ...]] = {}
        task = result._calls[failed_at]._task
        for at, call in enumerate(result._calls):
            if at <= failed_at or (call._task is task) is not same_task:
                continue
            found[at] = (*_key(call), *map(id, call._ways), result._code[at])
        return found

    over: list[int] = []
    for same_task, unmatched in ((True, _left_over), (False, _more_of)):
        after = kinds(failed, same_task=same_task)
        expected = list(kinds(before, same_task=same_task).values())
        at = list(after)
        over += [at[one] for one in unmatched(expected, list(after.values()))]
    return sorted(over)


def _left_over[K: Hashable](expected: Sequence[K], after: Sequence[K]) -> list[int]:
    """The positions in `after` left over once as many as can be are matched,
    in order, with `expected`. Of two alike, the later is matched."""
    left, right = len(expected), len(after)
    while left and right and expected[left - 1] == after[right - 1]:
        left, right = left - 1, right - 1
    # Only calls that both made can be matched, so the others are left out of
    # the matching, which then takes time for the rest only.
    shared = set(expected[:left]) & set(after[:right])
    expected = [call for call in expected[:left] if call in shared]
    kept = [at for at in range(right) if after[at] in shared]
    over = set(range(right)) - set(kept)
    # How many can be matched of the first of each.
    most = [[0] * (len(kept) + 1)]
    for one in expected:
        above, row = most[-1], [0]
        for at, other in enumerate(kept):
            matched = one == after[other]
            row.append(above[at] + 1 if matched else max(above[at + 1], row[at]))
        most.append(row)
    left, right = len(expected), len(kept)
    while right:
        if left and expected[left - 1] == after[kept[right - 1]]:
            left, right = left - 1, right - 1
        elif left and most[left - 1][right] == most[left][right]:
            left -= 1
        else:
            right -= 1
            over.add(kept[right])
    return sorted(over)


def _more_of[K: Hashable](expected: Sequence[K], after: Sequence[K]) -> list[int]:
    """The positions in `after` of the calls there are more of than in
    `expected`. Of those alike, the earlier are left over. Their order does not
    count, as a failure changes the turns tasks take."""
    more = Counter(after)
    more.subtract(expected)
    over: list[int] = []
    for at, call in enumerate(after):
        if more[call] > 0:
            more[call] -= 1
            over.append(at)
    return over


def _is_try(result: Result[object], start: _Start, call: Call) -> bool:
    """Whether `call` tries again the one `start` fails on every try, or is one
    of the calls it fails all of."""
    if start.at >= len(result._calls):
        return False
    first = result._calls[start.at]
    if start.every:
        return _key(call) == _key(first)
    tries = start.tries
    if tries is None:
        return False
    # Whose a file is was found out before the run, for every file that led to
    # the tries: finding it out makes calls that the run may have replaced.
    files = {file for file, _, _ in tries.lines}
    return (
        _key(call) == _key(first)
        and (
            _given(call) == _given(first)
            if tries.alike
            else tuple(line for line in call._lines if line[0] in files) == tries.lines
        )
        and all(
            nth < len(call.args)
            and nth < len(first.args)
            and _equal(first.args[nth], call.args[nth])
            for nth in tries.args
        )
        and all(
            name in call.kwargs
            and name in first.kwargs
            and _equal(first.kwargs[name], call.kwargs[name])
            for name in tries.kwargs
        )
    )


def _meets(
    result: Result[object], call: Call, tries: Sequence[_Start]
) -> tuple[_Start | None, list[int]]:
    """The one of the calls `result` is to fail whose failure `call`, its next, meets,
    and where those are that let one through for the first time, having failed as many
    tries as they do.
    `tries` are the calls that fail on every try, or that fail with every other, that
    `call` is a try of."""
    at = len(result._calls)
    let_through: list[int] = []
    for start in result._starts:
        if start.failure not in call._ways:
            continue
        if at in start.planned:
            if result._planned[at] != _key(call):
                continue
        elif start not in tries or (start.tries and at < start.tries.at):
            continue
        elif result._tried[start.at] >= start.most:
            if start.at not in result._let_through:
                let_through.append(start.at)
            continue
        return start, let_through
    return None, let_through


def _key(call: Call) -> tuple[Patch, int | None]:
    return (call._patch, call._step)


def _named_call(call: Call) -> str:
    """The call without its arguments, which runs are not compared by."""
    step = "" if call._step is None else f" step {call._step}"
    return f"{call._patch}{step}"


def _named_run[R](result: Result[R], named: Callable[[Call], str] | None = None) -> str:
    named = named or _named_call
    failing = [
        f"call #{start.at} to {named(result._calls[start.at])}"
        f"{' and every one after it' if start.every else ''} failing with"
        f" {start.failure}{_how_often(result, start)}"
        for start in result._starts
        if start.at < len(result._calls)
    ]
    return ", then ".join(failing) or "no call failing"


def _how_often[R](result: Result[R], start: _Start) -> str:
    if start.every:
        let_through = start.at in result._let_through
        return f", and let through after {start.most} calls" if let_through else ""
    if start.tries is None:
        return ""
    if start.at in result._let_through:
        return f" on {_MOST_TRIES} tries, and let through after them"
    return " on every try"
