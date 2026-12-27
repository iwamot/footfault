"""What a case says of its run: the calls it failed, with their arguments, where
they were made, and what came after."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from footfault import Boundary, Case, cases, raises


class Refused(Exception):
    pass


class Plain:
    """Says nothing of itself but where it is in memory."""


class Broken:
    def __repr__(self) -> str:
        raise ValueError


class Named:
    def __repr__(self) -> str:
        return f"Named({object.__repr__(self)})"


def failed(target: Callable[[], object], *boundaries: Boundary) -> list[Case[object]]:
    _, *runs = cases(target, boundaries)
    return runs


def given(*args: object, **kwargs: object) -> str:
    """The arguments as a case shows them."""
    api = SimpleNamespace(send=lambda *_, **__: None)

    def target() -> None:
        with contextlib.suppress(Refused):
            api.send(*args, **kwargs)

    (case,) = failed(target, Boundary(api.send, failures=[raises(Refused)]))
    said = re.fullmatch(
        r"call #0 to SimpleNamespace\.send\((.*)\) failing with Refused\(\)", str(case)
    )
    assert said is not None
    return said[1]


@pytest.mark.parametrize(
    ("args", "kwargs", "shown"),
    [
        ((), {}, ""),
        (("a", 1), {"to": None}, "'a', 1, to=None"),
        ((["pg_dump", "-Fc", "shop"],), {}, "['pg_dump', '-Fc', 'shop']"),
        ((Plain(), Broken()), {}, "<Plain>, <Broken instance>"),
        ((Named(), [Plain()]), {}, "Named(<test_explained.Named object>), [<Plain>]"),
        ((Path("data/index.json"),), {}, "PosixPath('data/index.json')"),
    ],
)
def test_a_case_shows_the_arguments_of_the_call_it_failed(
    args: tuple[object, ...], kwargs: dict[str, object], shown: str
):
    assert given(*args, **kwargs).replace("tests.", "") == shown


@pytest.mark.parametrize(
    "large",
    [
        "x" * 10_000,
        b"x" * 10_000,
        list(range(10_000)),
        {n: str(n) for n in range(10_000)},
        Path("/x" * 5_000),
    ],
)
def test_large_arguments_stay_on_a_line(large: object):
    # The first is shown, if cut; the rest only while there is room.
    assert len(given(large)) <= 80
    shown = given(large, *[large] * 9, last=large)
    assert len(shown) <= 90
    assert shown.endswith(", ...")


class Client:
    def send(self, to: object) -> None:
        pass

    @classmethod
    def ask(cls, to: object) -> None:
        pass

    @staticmethod
    def tell(client: object, to: object) -> None:
        pass


@pytest.mark.parametrize("owner", [Client, Client()])
@pytest.mark.parametrize(
    ("name", "call", "shown"),
    [
        ("send", lambda client: client.send("a"), "send('a')"),
        ("ask", lambda client: client.ask("a"), "ask('a')"),
        # The client is one of the arguments given here.
        ("tell", lambda client: client.tell(client, "a"), "tell(<Client>, 'a')"),
    ],
)
def test_what_a_method_is_bound_to_is_not_shown(
    owner: object, name: str, call: Callable[[Client], None], shown: str
):
    client = owner if isinstance(owner, Client) else Client()

    def target() -> None:
        with contextlib.suppress(Refused):
            call(client)

    (case,) = failed(target, Boundary(getattr(owner, name), failures=[raises(Refused)]))

    assert str(case) == f"call #0 to Client.{shown} failing with Refused()"


def test_saying_what_an_argument_is_does_not_count_as_a_call_of_the_run():
    api = SimpleNamespace(name=lambda: "x", send=lambda what: None)

    class Asks:
        def __repr__(self) -> str:
            return f"Asks({api.name()})"

    boundaries = [
        Boundary(getattr(api, name), failures=[raises(Refused)])
        for name in ("name", "send")
    ]
    runs = cases(lambda: api.send(Asks()), boundaries)
    happy = next(runs)
    with pytest.raises(Refused) as escaped:
        next(runs)

    assert [call.boundary.name for call in happy.calls] == ["send"]
    assert escaped.value.__notes__[0] == (
        "footfault: call #0 to SimpleNamespace.send(Asks(x)) failing with Refused()"
    )


def streamed() -> Iterator[str]:
    yield "a"


def test_a_case_explains_what_led_to_its_failure_and_what_followed():
    api = SimpleNamespace(post=lambda text: None, read=streamed)

    def post(text: str) -> bool:
        try:
            api.post(text)
        except Refused:
            return False
        return True

    def target() -> int:
        sent = 0
        for n in range(3):
            sent += any(post(str(n)) for _ in range(2))
        list(api.read())
        return sent

    runs = failed(
        target,
        Boundary(api.post, failures=[raises(Refused)]),
        Boundary(api.read),
    )

    once, _, _, every, *_ = (re.sub(r":\d+", ":N", case.explain()) for case in runs)
    made = "call #0 was made at tests/test_explained.py:N in post"
    assert once.splitlines() == [
        "call #0 to SimpleNamespace.post('0') failing with Refused()",
        made,
        "    from tests/test_explained.py:N in <genexpr>",
        "    from tests/test_explained.py:N in target",
        (
            "after that: SimpleNamespace.post('0'), SimpleNamespace.post('1'),"
            " SimpleNamespace.post('2'), test_explained.streamed() step 0,"
            " test_explained.streamed() step 1"
        ),
        "the target returned 3",
    ]
    first, *_, after, returned = every.splitlines()
    assert first == (
        "call #0 to SimpleNamespace.post('0') failing with Refused() on every try"
    )
    assert [after, returned] == [
        (
            "after that: SimpleNamespace.post('0') (failed),"
            " SimpleNamespace.post('1'), SimpleNamespace.post('2'),"
            " test_explained.streamed() step 0, test_explained.streamed() step 1"
        ),
        "the target returned 2",
    ]


def test_the_run_with_none_failing_lists_the_calls_that_are_failed():
    api = SimpleNamespace(get=lambda n: n, read=streamed, undo=lambda: None)

    def target() -> int:
        return api.get(1) + api.get(2) + len(list(api.read()))

    first = raises(Refused, when=lambda n: n == 1)
    boundaries = [
        Boundary(api.get, failures=[first]),
        Boundary(api.read),
        Boundary(api.undo, failures=[raises(Refused)]),
    ]
    happy = next(cases(target, boundaries))

    place = "at tests/test_explained.py:N in target"
    assert re.sub(r":\d+", ":N", happy.explain()).splitlines() == [
        "no call failing",
        f"call #0 to SimpleNamespace.get(1) {place}",
        f"call #1 to SimpleNamespace.get(2) {place} (has no failure)",
        f"call #2 to test_explained.streamed() step 0 {place} (has no failure)",
        f"call #3 to test_explained.streamed() step 1 {place} (has no failure)",
        "not called: SimpleNamespace.undo",
        "the target returned 4",
    ]


def test_the_first_and_the_last_of_many_calls_that_followed_are_named():
    api = SimpleNamespace(get=lambda n: None)

    def target() -> None:
        for n in range(9):
            with contextlib.suppress(Refused):
                api.get(n)

    first, second, third, *_ = failed(
        target, Boundary(api.get, failures=[raises(Refused)])
    )

    def followed(case: Case[object]) -> str:
        *_, line, _ = case.explain().splitlines()
        return line.replace("SimpleNamespace.", "")

    assert followed(first) == (
        "after that: get(1), get(2), get(3), 3 more, get(7), get(8)"
    )
    assert followed(second) == (
        "after that: get(2), get(3), get(4), 2 more, get(7), get(8)"
    )
    assert followed(third) == (
        "after that: get(3), get(4), get(5), get(6), get(7), get(8)"
    )


def test_the_runs_failing_two_calls_do_not_keep_what_the_others_were_given():
    """A run failing one call is planned from as the last runs are made, by
    which time what it sent is gone."""
    api = SimpleNamespace(send=lambda what: None, note=lambda: None)
    kept: list[int] = []

    class Large:
        def __init__(self) -> None:
            kept.append(1)

        def __del__(self) -> None:
            kept.pop()

    def target() -> None:
        for _ in range(10):
            try:
                api.send(Large())
            except Refused:
                with contextlib.suppress(Refused):
                    api.note()

    boundaries = [
        Boundary(getattr(api, name), failures=[raises(Refused)])
        for name in ("send", "note")
    ]
    most = max(len(kept) for _ in cases(target, boundaries))

    # Those of the run with none failing, which every run is planned from, of
    # the run looked at, and of the one before it.
    assert most <= 30


def test_what_was_called_between_two_failures_is_told():
    api = SimpleNamespace(get=lambda: None, undo=lambda: None)

    def target() -> None:
        for _ in range(3):
            with contextlib.suppress(Refused):
                return api.get()
        with contextlib.suppress(Refused):
            api.undo()
        return None

    boundaries = [
        Boundary(api.get, failures=[raises(Refused)]),
        Boundary(api.undo, failures=[raises(Refused)]),
    ]
    *_, both = cases(target, boundaries)

    _, first, between, second, after, _ = both.explain().splitlines()
    assert first.startswith("call #0 was made at")
    assert between == (
        "after that: SimpleNamespace.get() (failed), SimpleNamespace.get() (failed)"
    )
    assert second.startswith("call #3 was made at")
    assert after == "after that: no more calls"


def test_a_call_in_an_assertion_is_told_shortly():
    api = SimpleNamespace(put=lambda name: None)

    def target() -> None:
        with contextlib.suppress(Refused):
            api.put("a")

    happy, failed = cases(target, [Boundary(api.put, failures=[raises(Refused)])])

    assert repr(happy.calls) == "[<Call to SimpleNamespace.put('a')>]"
    assert repr(failed.failed_calls) == (
        "[<Call to SimpleNamespace.put('a') failing with Refused()>]"
    )
