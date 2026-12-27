"""How a run is known to take a path that no run before it had."""

from __future__ import annotations

import contextlib
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from types import FunctionType, SimpleNamespace

import pytest

from footfault import Boundary, cases, raises


class Refused(Exception):
    pass


def failed(
    target: Callable[[], object], api: SimpleNamespace, *names: str
) -> list[list[str]]:
    """The names of the calls each run failed, in order."""
    boundaries = [Boundary(api, name, failures=[raises(Refused)]) for name in names]
    return [
        [call.boundary.name for call in case.failed_calls]
        for case in cases(target, boundaries)
    ]


def service(*names: str) -> SimpleNamespace:
    return SimpleNamespace(**dict.fromkeys(names, lambda: None))


def test_the_same_clean_up_after_like_failures_is_failed_once():
    api = service("save", "undo")

    def target() -> None:
        for _ in range(3):
            try:
                api.save()
            except Refused:
                with contextlib.suppress(Refused):
                    api.undo()

    assert failed(target, api, "save", "undo") == [
        [],
        ["save"],
        ["save"],
        ["save"],
        ["save", "undo"],
    ]


def test_a_clean_up_of_its_own_for_each_call_is_failed_for_each():
    api = service("save", "send", "undo")

    def target() -> None:
        try:
            api.save()
        except Refused:
            with contextlib.suppress(Refused):
                api.undo()
        try:
            api.send()
        except Refused:
            with contextlib.suppress(Refused):
                api.undo()

    assert failed(target, api, "save", "send", "undo") == [
        [],
        ["save"],
        ["send"],
        ["save", "undo"],
        ["send", "undo"],
    ]


def save(api: SimpleNamespace) -> str:
    try:
        api.save()
    except Refused:
        try:
            api.undo()
        except Refused:
            return "left behind"
        return "undone"
    return "saved"


def test_code_installed_as_a_library_has_what_it_does_about_a_failure_failed():
    """Its lines are not followed, so a call is new where its boundary is."""
    installed = Path(sysconfig.get_path("purelib"), "installed_code.py")
    code = save.__code__.replace(co_filename=str(installed))
    installed_save = FunctionType(code, globals())
    api = service("save", "undo")

    runs = failed(lambda: installed_save(api), api, "save", "undo")

    assert runs == [[], ["save"], ["save", "undo"]]


def tools() -> list[str | None]:
    return [sys.monitoring.get_tool(each) for each in range(6)]


def test_the_place_a_run_takes_among_the_monitoring_tools_is_given_back():
    api = service("save")
    before = tools()
    during: list[list[str | None]] = []

    def target() -> None:
        during.append(tools())
        api.save()

    with pytest.raises(Refused):
        failed(target, api, "save")

    assert tools() == before
    assert all("footfault" in each for each in during)


def test_a_run_is_refused_when_other_tools_have_every_place():
    api = service("save")
    real = api.save
    taken = [each for each, tool in enumerate(tools()) if tool is None]
    for each in taken:
        sys.monitoring.use_tool_id(each, "another")
    try:
        with pytest.raises(RuntimeError, match=r"sys\.monitoring"):
            failed(lambda: api.save(), api, "save")
    finally:
        for each in taken:
            sys.monitoring.free_tool_id(each)

    assert api.save is real
