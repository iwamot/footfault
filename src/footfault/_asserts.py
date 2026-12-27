"""Whether an assertion got to an `assert`, or passed without looking."""

from __future__ import annotations

import ast
import functools
import os
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import CodeType

from footfault._paths import taken_tool
from footfault._runs import _whose

_MONITORING = sys.monitoring
_EVENTS = _MONITORING.events
# Where `pytest.raises`, `pytest.warns`, and those like them are.
_PYTEST = tuple(
    f"{os.sep}_pytest{os.sep}{name}" for name in ("raises.py", "recwarn.py")
)
# Where something starts or ends in a file: a line, and a column of it.
_Place = tuple[int, int]


class Asserts:
    """Tells whether an assertion got to an `assert`, a call at a time.

    What counts is an `assert` in the assertion, or a function it calls that is
    named after asserting or is one of pytest's. In an assertion with no `assert`
    of its own, those of the functions it calls count too. They do not in one
    that has its own, as they can be about something else on the way there.
    """

    def __init__(self) -> None:
        # By the `id` of the code, as two that are alike are equal. The code is
        # kept with it, so that no other gets the `id`.
        self._known: dict[int, tuple[CodeType, dict[int, _Place] | None]] = {}
        # The `assert`s that assertions got to, of all the calls.
        self._got_to: set[tuple[str, _Place]] = set()
        self._own: set[int] = set()
        self._watched: dict[int, CodeType] = {}
        self._in_own = False
        self._in_others = False
        self._tool = 0

    @contextmanager
    def followed(self, assertion: Callable[..., object]) -> Generator[None]:
        """Follow the assertion while it is called, for `reached` to tell."""
        own = _codes(assertion)
        self._own = {id(code) for code in own}
        self._in_own = self._in_others = False
        self._tool = tool = taken_tool()
        try:
            callbacks: dict[int, Callable[..., object]] = {
                _EVENTS.PY_START: self._start,
                _EVENTS.INSTRUCTION: self._instruction,
            }
            for event, callback in callbacks.items():
                _MONITORING.register_callback(tool, event, callback)
            _MONITORING.set_events(tool, _EVENTS.PY_START)
            yield
        finally:
            _MONITORING.set_events(tool, _EVENTS.NO_EVENTS)
            for code in self._watched.values():
                _MONITORING.set_local_events(tool, code, _EVENTS.NO_EVENTS)
            self._watched.clear()
            for event in (_EVENTS.PY_START, _EVENTS.INSTRUCTION):
                _MONITORING.register_callback(tool, event, None)
            _MONITORING.free_tool_id(tool)
        asserted = [self._asserted(code) for code in own]
        if None in asserted:
            # Without its source, there is no telling.
            self._in_own = True
        elif not any(asserted):
            self._in_own = self._in_own or self._in_others

    @property
    def reached(self) -> bool:
        """Whether the last assertion followed got to an `assert`."""
        return self._in_own

    def left(self, assertion: Callable[..., object]) -> list[int]:
        """The lines of the assertion's own `assert`s that no call of it got to."""
        places = {
            (code.co_filename, place)
            for code in _codes(assertion)
            for place in (self._asserted(code) or {}).values()
        }
        return sorted({line for _, (line, _) in places - self._got_to})

    def _start(self, code: CodeType, at: int) -> None:
        if code.co_name.startswith("assert") or code.co_filename.endswith(_PYTEST):
            # This is called from the function that starts, and that from the
            # one that asks for it.
            asking = sys._getframe(1).f_back
            if asking is not None and id(asking.f_code) in self._own:
                self._in_own = True
            else:
                self._in_others = True
        if id(code) in self._watched:
            return
        if id(code) not in self._own and _whose(code.co_filename) != "code":
            return
        if self._asserted(code):
            self._watched[id(code)] = code
            _MONITORING.set_local_events(self._tool, code, _EVENTS.INSTRUCTION)

    def _instruction(self, code: CodeType, at: int) -> None:
        place = (self._asserted(code) or {}).get(at)
        if place is None:
            return
        if id(code) in self._own:
            self._in_own = True
            self._got_to.add((code.co_filename, place))
        else:
            self._in_others = True

    def _asserted(self, code: CodeType) -> dict[int, _Place] | None:
        """The instructions of a code that are of an `assert`, each with where that
        starts, unless its source cannot be read."""
        known = self._known.get(id(code))
        if known is None:
            known = self._known[id(code)] = (code, _asserted(code))
        return known[1]


def _codes(assertion: Callable[..., object]) -> list[CodeType]:
    """The code of an assertion, with that of the functions made in it."""
    while isinstance(assertion, functools.partial):
        assertion = assertion.func
    code = getattr(assertion, "__code__", None)
    if code is None:
        code = getattr(type(assertion).__call__, "__code__", None)
    codes = [code] if isinstance(code, CodeType) else []
    for each in codes:
        codes += [inner for inner in each.co_consts if isinstance(inner, CodeType)]
    return codes


def _asserted(code: CodeType) -> dict[int, _Place] | None:
    try:
        source = Path(code.co_filename).read_bytes()
        asserts = _asserts(source)
    except (OSError, SyntaxError, ValueError):
        return None
    return {
        # Each instruction takes two bytes.
        2 * nth: start
        for nth, (line, end_line, column, end_column) in enumerate(code.co_positions())
        if line is not None and end_line is not None
        for start, end in asserts
        # Python can be told to keep the lines alone.
        if start <= (line, start[1] if column is None else column)
        and (end_line, end[1] if end_column is None else end_column) <= end
    }


@functools.lru_cache(maxsize=16)
def _asserts(source: bytes) -> tuple[tuple[_Place, _Place], ...]:
    """Where each `assert` of a file starts and ends."""
    return tuple(
        (
            (node.lineno, node.col_offset),
            (node.end_lineno or node.lineno, node.end_col_offset or 0),
        )
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assert)
    )
