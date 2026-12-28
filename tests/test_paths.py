"""How a run is known to take a path that no run before it had."""

from __future__ import annotations

import contextlib
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from types import FunctionType, SimpleNamespace

import pytest

from footfault import Failure, Patch, run
from footfault._paths import Paths, in_library


class Refused(Exception):
    pass


def failed(
    target: Callable[[], object], api: SimpleNamespace, *names: str
) -> list[list[str]]:
    """The names of the calls each run failed, in order."""
    patches = [Patch(getattr(api, name), failures=[Failure(Refused)]) for name in names]
    return [
        [
            str(call).partition(".")[2].partition("(")[0]
            for call in result.failed_calls()
        ]
        for result in run(target, patches)
    ]


def service(*names: str) -> SimpleNamespace:
    return SimpleNamespace(**{name: lambda _=name: None for name in names})


def test_the_same_clean_up_is_failed_in_every_way_once_and_then_in_the_first():
    api = service("save", "undo")
    ways = [Failure(Refused), Failure(TimeoutError)]
    patches = [
        Patch(api.save, failures=[Failure(Refused)]),
        Patch(api.undo, failures=ways),
    ]

    def target() -> None:
        for _ in range(3):
            try:
                api.save()
            except Refused:
                with contextlib.suppress(Refused, TimeoutError):
                    api.undo()

    runs = [
        [(call.args, call.failure) for call in result.failed_calls(to=api.undo)]
        for result in run(target, patches)
    ]

    assert runs == [
        *[[]] * 4,
        [((), ways[0])],
        [((), ways[1])],
        # Every `save` fails.
        [],
        # No new path led to these.
        [((), ways[0])],
        [((), ways[0])],
    ]


def test_a_clean_up_whose_first_failure_opens_a_path_is_failed_in_every_way():
    """What failing it leads to depends on what the code holds by then, which no
    path tells before it fails."""
    api = service("open", "send", "note", "close")
    ways = [Failure(Refused), Failure(TimeoutError)]
    failures = {"open": ways[:1], "send": ways[:1], "note": ways, "close": ways}
    patches = [Patch(getattr(api, name), failures=failures[name]) for name in failures]
    held: list[str] = []

    def work() -> None:
        for name, call in (("nothing", api.open), ("stream", api.send)):
            try:
                call()
            except Refused:
                api.note()
                return
            held.append(name)

    def target() -> None:
        try:
            work()
        except (Refused, TimeoutError):
            if held:
                with contextlib.suppress(Refused, TimeoutError):
                    api.close()

    runs = [
        [
            (str(call).partition(".")[2].partition("(")[0], call.failure is ways[1])
            for call in result.failed_calls()
        ]
        for result in run(target, patches, reset=[held.clear])
        if result.failures()
    ]

    assert runs == [
        [("open", False)],
        [("send", False)],
        [("open", False), ("note", False)],
        [("open", False), ("note", True)],
        [("send", False), ("note", False)],
        [("send", False), ("note", True)],
        [("send", False), ("note", False), ("close", False)],
        [("send", False), ("note", False), ("close", True)],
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


def follows(file: Path) -> bool:
    """Whether the lines of a file are followed, as those of the code are."""
    code = save.__code__.replace(co_filename=str(file))
    placed = FunctionType(code, globals())
    api = service("save", "undo")
    patch = Patch(api.save, failures=[Failure(Refused)])
    undo = Patch(
        api.undo,
        failures=[Failure(Refused), Failure(OSError)],
    )

    def target() -> None:
        with contextlib.suppress(Refused):
            api.save()
        with contextlib.suppress(Refused, OSError):
            api.undo()
        with contextlib.suppress(Refused, OSError):
            placed(api)

    last = [
        result.failed_calls()[-1].failure
        for result in run(target, [patch, undo])
        if len(result.failed_calls()) == 2
    ]
    return undo.failures[1] in last


@pytest.mark.parametrize(
    "where",
    [
        sysconfig.get_path("purelib"),
        # That of an environment this one is laid over, as by `uv run --with`.
        "/project/.venv/lib/python3.12/site-packages",
        "/usr/lib/python3/dist-packages",
    ],
)
def test_the_lines_of_an_installed_library_are_not_followed(where: str):
    assert not follows(Path(where, "installed.py"))


def test_the_lines_of_a_library_linked_from_where_it_is_installed_are_not_followed(
    tmp_path: Path,
):
    kept = tmp_path / "cache" / "installed.py"
    kept.parent.mkdir()
    kept.touch()
    linked = tmp_path / "site-packages" / "installed.py"
    linked.parent.mkdir()
    linked.symlink_to(kept)

    assert not follows(linked)


@pytest.mark.parametrize("folder", ["src", "my-site-packages", "site-packages-demo"])
def test_the_lines_of_code_kept_elsewhere_are_followed(folder: str):
    """As those of a project, or of a library installed as editable, are."""
    assert follows(Path("/project", folder, "installed.py"))


def test_code_installed_as_a_library_has_what_it_does_about_a_failure_failed():
    """Its lines are not followed, so a call is new where its patch is."""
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


@pytest.mark.parametrize("folder", ["site-packages", "dist-packages"])
def test_a_file_is_of_a_library_where_a_folder_above_it_is_for_those(folder: str):
    for start in ("", "/venv/lib", "/a b/é"):
        for end in ("a.py", "a/b/c.py"):
            assert in_library(f"{start}/{folder}/{end}")
            for other in (f"my-{folder}", f"{folder}-old", folder.upper(), "src"):
                assert not in_library(f"{start}/{other}/{end}")
        assert not in_library(f"{start}/{folder}")


def test_paths_skip_the_files_of_the_given_places_and_of_libraries():
    files = ["/a/x.py", "/a/b/x.py", "/ab/x.py", "/c/site-packages/x.py", "x/a/y.py"]
    under = {"/a/": files[:2], "/a/b/": files[1:2], "/ab": files[2:3], "/d": []}
    for one in under:
        for other in under:
            for places in ((), (one,), (one, other)):
                skipped = {file for file in files if Paths(places)._skips(file)}
                given = {file for place in places for file in under[place]}
                assert skipped == given | {"/c/site-packages/x.py"}
