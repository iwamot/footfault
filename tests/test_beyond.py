"""The outside calls a run makes that are not among its patches are listed, by
names that patches for them can be given."""

from __future__ import annotations

import builtins
import contextlib
import gzip
import http.client
import importlib.metadata
import importlib.util
import json
import logging.handlers
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
import threading
import urllib.request
from collections.abc import Callable, Iterator
from itertools import product
from pathlib import Path
from types import FunctionType, SimpleNamespace

import pytest

from footfault import Failure, NoCallToFailError, Patch, run
from footfault._outside import _EVENTS, Made, Step, called, made

pytest_plugins = ["pytester"]

api = SimpleNamespace(send=lambda: None)
SEND = Patch(api.send, failures=[Failure(OSError)])


def listed(target: Callable[[], object], *patches: Patch) -> list[str]:
    """What the run with nothing failing lists as not among its patches."""

    def with_a_patch() -> None:
        api.send()
        target()

    happy = next(run(with_a_patch, [SEND, *patches]))
    start = "not patched: "
    return [
        line.removeprefix(start)
        for line in happy.explain().splitlines()
        if line.startswith(start)
    ]


IMPORTS = """\
import gzip, os, shutil, socket, sqlite3, subprocess, sys, tempfile, traceback
from pathlib import Path
def run():
"""


def running(*lines: str, file: str = "app.py") -> Callable[[], object]:
    """The function `run` of a file with `lines` as its body, from line 4 on."""
    body = "".join(f"    {line}\n" for line in lines)
    Path(file).write_text(IMPORTS + body)
    spec = importlib.util.spec_from_file_location(Path(file).stem, file)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


# Connects and sends with nobody there.
UDP = "socket.socket(type=socket.SOCK_DGRAM)"

CALLS: list[tuple[object, str, str]] = [
    (builtins, "open", "open('b', 'w').close()"),
    (builtins, "open", "open('a').close()"),
    (os, "open", "os.close(os.open('a', os.O_RDONLY))"),
    (os, "remove", "os.remove('a')"),
    (os, "unlink", "os.unlink('a')"),
    (os, "rename", "os.rename('a', 'b')"),
    (os, "replace", "os.replace('a', 'b')"),
    (os, "mkdir", "os.mkdir('d')"),
    (os, "makedirs", "os.makedirs('d/e')"),
    (os, "rmdir", "os.rmdir('empty')"),
    (os, "chmod", "os.chmod('a', 0o600)"),
    (os, "symlink", "os.symlink('a', 'b')"),
    (os, "system", "os.system('exit 0')"),
    (Path, "write_text", "Path('b').write_text('x')"),
    (Path, "read_text", "Path('a').read_text()"),
    (Path, "unlink", "Path('a').unlink()"),
    (shutil, "copyfile", "shutil.copyfile('a', 'b')"),
    (shutil, "rmtree", "shutil.rmtree('empty')"),
    (gzip, "open", "gzip.open('b', 'wb').close()"),
    (tempfile, "mkstemp", "os.close(tempfile.mkstemp(dir='.')[0])"),
    (tempfile, "TemporaryDirectory", "tempfile.TemporaryDirectory(dir='.').cleanup()"),
    (sqlite3, "connect", "sqlite3.connect('db').close()"),
    (subprocess, "run", "subprocess.run([sys.executable, '-c', ''])"),
    (subprocess, "Popen", "subprocess.Popen([sys.executable, '-c', '']).wait()"),
    (socket, "getaddrinfo", "socket.getaddrinfo('127.0.0.1', 9)"),
    (socket.socket, "connect", f"with {UDP} as s: s.connect(('127.0.0.1', 9))"),
    (socket.socket, "connect_ex", f"with {UDP} as s: s.connect_ex(('127.0.0.1', 9))"),
    (socket.socket, "sendto", f"with {UDP} as s: s.sendto(b'', ('127.0.0.1', 9))"),
]


@pytest.fixture(autouse=True)
def fill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Start in a directory with a file and an empty directory, and only those."""
    monkeypatch.chdir(tmp_path)

    def fill() -> None:
        for left in tmp_path.iterdir():
            shutil.rmtree(left) if left.is_dir() else left.unlink()
        Path("a").write_text("x")
        Path("empty").mkdir()

    fill()
    return fill


def step_in(function: object) -> Step:
    """A line of a function, or of what a class makes its instances with."""
    made = vars(function)["__init__"] if isinstance(function, type) else function
    assert isinstance(made, FunctionType)
    return Step(made.__code__.co_filename, 1, made.__code__, made.__module__)


# Written in Python: functions, classes and methods, of a module, of a package that
# gives what a module inside it defines, and of a module inside a package.
WRITTEN: list[Callable[..., object]] = [
    *(shutil.copy, os.makedirs, subprocess.run, subprocess.Popen, tempfile.mkstemp),
    *(json.dumps, json.JSONEncoder, json.JSONEncoder.encode, json.decoder.JSONDecoder),
    *(Path.unlink, Path.write_text, tempfile.TemporaryDirectory),
    *(urllib.request.urlopen, urllib.request.Request),
    *(http.client.HTTPConnection, http.client.HTTPConnection.request),
    *(importlib.util.find_spec, importlib.metadata.version, importlib.import_module),
    *(logging.handlers.SocketHandler, logging.FileHandler, logging.getLogger),
]


def test_a_function_is_named_as_a_patch_of_it_is():
    for function in WRITTEN:
        assert step_in(function).named == str(Patch(function))


# What Python reports as an event of another name.
REPORTED = {
    "os.unlink": "os.remove",
    "os.replace": "os.rename",
    "socket.connect_ex": "socket.connect",
}


def test_what_a_line_called_is_the_function_it_went_on_to():
    between = [shutil.copy, Path.unlink, urllib.request.urlopen]
    # What enters the context manager that a generator was made into.
    entering = contextlib._GeneratorContextManager.__enter__
    for size in range(4):
        for led in product([*between, entering], repeat=size):
            steps = (*map(step_in, led), step_in(running), step_in(listed))
            names = [str(Patch(each)) for each in led if each is not entering]

            for event in ("os.mkdir", "os.remove", "open"):
                expected = names[-1] if names else event
                assert called(steps, size, event) == expected


def test_what_is_not_written_in_python_is_told_by_the_name_the_line_has_for_it():
    for owner, name, code in CALLS:
        function = getattr(owner, name)
        if isinstance(function, FunctionType | type):
            continue
        named = str(Patch(function)).removeprefix("builtins.")
        event = REPORTED.get(named, named)

        assert called((step_in(running(code)),), 0, event) == named
        # A line that got it by another name does not tell which one it is.
        assert called((step_in(running("made('a')")),), 0, event) == event


def test_an_event_of_a_file_opened_tells_whether_it_is_only_read():
    # Every mode of open(), and every way os.open() can be asked to open a file.
    kinds = [f"{one}{text}" for one in "rwax" for text in ("", "b", "t")]
    for mode in [*kinds, *(f"{kind}+" for kind in kinds), "+rb", "br", "tw"]:
        only_read = "r" in mode and "+" not in mode
        for flags in (os.O_RDONLY, os.O_RDWR | os.O_CREAT):
            assert made("open", ("f", mode, flags)) == Made("open", "f", only_read)
    more = [0, os.O_CREAT, os.O_EXCL | os.O_CREAT, os.O_TRUNC, os.O_APPEND]
    for access, other in product((os.O_RDONLY, os.O_WRONLY, os.O_RDWR), more):
        found = made("open", ("f", None, access | other))
        assert found == Made("os.open", "f", access == os.O_RDONLY)


# The arguments of each event, as the documentation of Python lists them: "it" is
# the file, the address, the command or the database that the call is for.
EVENTS = {
    "os.chmod": ("it", "mode", "dir_fd"),
    "os.link": ("it", "dst", "src_dir_fd", "dst_dir_fd"),
    "os.mkdir": ("it", "mode", "dir_fd"),
    "os.posix_spawn": ("it", "argv", "env"),
    "os.remove": ("it", "dir_fd"),
    "os.rename": ("it", "dst", "src_dir_fd", "dst_dir_fd"),
    "os.rmdir": ("it", "dir_fd"),
    "os.symlink": ("it", "dst", "dir_fd"),
    "os.system": ("it",),
    "os.truncate": ("it", "length"),
    "socket.connect": ("self", "it"),
    "socket.getaddrinfo": ("it", "port", "family", "type", "protocol"),
    "socket.sendto": ("self", "it"),
    "sqlite3.connect": ("it",),
    "subprocess.Popen": ("executable", "it", "cwd", "env"),
}


def test_an_event_of_another_call_tells_what_it_was_called_for():
    assert {*EVENTS, "open"} == {*_EVENTS}
    for event, args in EVENTS.items():
        assert made(event, args) == Made(event, "it")


def nameless(line: str) -> str:
    """A line without its arguments, which can hold a name made up in the run."""
    return re.sub(r"\(.*\)", "", line)


@pytest.mark.parametrize(("owner", "name", "code"), CALLS, ids=[c for *_, c in CALLS])
def test_an_outside_call_is_listed_by_the_name_its_patch_has(
    owner: object, name: str, code: str, fill: Callable[[], None]
):
    patch = Patch(getattr(owner, name))

    first, *more = listed(running(code))
    fill()
    after = listed(running(code), patch)

    assert first.startswith(f"{str(patch).removeprefix('builtins.')}(")
    assert " at app.py:" in first
    # Given that patch, the run calls it, and it is listed no more.
    assert [nameless(line) for line in after] == [nameless(line) for line in more]


@pytest.mark.parametrize(
    "lines",
    [
        # Nothing outside.
        ["sorted([2, 1])"],
        # Imported from a file.
        ["import app_settings"],
        # Read from Python, the system and a library.
        ["open(os.__file__).close()"],
        ["open('/etc/hosts').close()"],
        ["os.close(os.open('/etc/hosts', os.O_RDONLY))"],
        [f"open({pytest.__file__!r}).close()"],
        ["open(os.devnull, 'w').close()"],
        # Opened by a number, after it was opened by its name.
        ["one, other = os.pipe()", "open(one).close()", "os.close(other)"],
        # The lines of a traceback, as logging an exception shows.
        ["try: 1 / 0", "except ZeroDivisionError: traceback.format_exc()"],
    ],
)
def test_what_comes_along_with_the_code_is_not_listed(
    lines: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    Path("app_settings.py").write_text("")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "app_settings", raising=False)

    assert listed(running(*lines)) == []


@pytest.mark.parametrize(
    ("call", "name"),
    [
        ("open('/etc/none/there', 'w')", "open"),
        ("open('/etc/none/there', 'x')", "open"),
        ("open('/etc/none/there', 'r+')", "open"),
        ("os.open('/etc/none/there', os.O_WRONLY)", "os.open"),
        ("os.open('/etc/none/there', os.O_RDWR)", "os.open"),
    ],
)
def test_a_file_written_among_those_of_the_system_is_listed(call: str, name: str):
    write = running(f"try: {call}", "except OSError: pass")

    assert listed(write) == [f"{name}('/etc/none/there') at app.py:4 in run"]


def test_a_method_of_the_same_name_does_not_change_what_a_call_is_named():
    lines = ("os.remove('a')", "Path('a').unlink(missing_ok=True)")

    assert listed(running(*lines)) == [
        "os.remove('a') at app.py:4 in run",
        "Path.unlink('a') at app.py:5 in run",
    ]


def test_a_line_that_makes_a_call_again_and_again_is_listed_once():
    lines = ("for name in 'bcd':", "    Path(name).touch()", "    Path(name).unlink()")

    assert listed(running(*lines)) == [
        "Path.touch('b') at app.py:5 in run",
        "Path.unlink('b') at app.py:6 in run",
    ]


def test_a_line_reached_in_two_ways_is_listed_once():
    lines = ("make = lambda name: os.mkdir(name)", "make('d')", "make('e')")

    assert listed(running(*lines)) == ["os.mkdir('d') at app.py:4 in <lambda>"]


def test_what_a_patched_function_does_is_its_own():
    copy = Patch(shutil.copyfile)
    stand_in = SimpleNamespace(save=lambda: Path("b").write_text("x"))
    save = Patch(stand_in.save)
    answered = Patch(os.remove, fake=lambda path: Path(path).unlink())
    remove = running("os.remove('a')")

    def target() -> None:
        shutil.copyfile("a", "c")
        stand_in.save()
        remove()

    assert listed(target, copy, save, answered) == []


def test_only_what_the_run_itself_does_is_listed():
    def before() -> None:
        Path("before").touch()

    runs = run(api.send, [], reset=[before])
    with pytest.raises(NoCallToFailError) as raised:
        next(runs)
    runs = run(lambda: api.send(), [SEND], reset=[before])
    happy = next(runs)
    Path("after").touch()

    assert "touch" not in str(raised.value)
    assert "not among" not in happy.explain()


def test_a_call_handed_to_a_thread_is_listed():
    make = running("os.mkdir('d')")

    def target() -> None:
        thread = threading.Thread(target=make)
        thread.start()
        thread.join()

    assert listed(target) == ["os.mkdir('d') at app.py:4 in run"]


@pytest.fixture
def library() -> Iterator[Path]:
    """A directory among those of the libraries."""
    with tempfile.TemporaryDirectory(dir=sysconfig.get_path("purelib")) as made:
        yield Path(made)


def test_a_call_only_a_library_leads_to_is_listed_by_the_line_of_the_library(
    library: Path,
):
    make = running("os.mkdir('d')", file=str(library / "library.py"))

    with pytest.raises(NoCallToFailError) as raised:
        next(run(make, []))

    assert "\n  os.mkdir('d') at " in str(raised.value)
    assert str(raised.value).endswith("library.py:4 in run")


def test_what_a_library_does_in_a_thread_of_its_own_is_not_listed(library: Path):
    make = running("os.mkdir('d')", file=str(library / "library.py"))

    def target() -> None:
        thread = threading.Thread(target=make)
        thread.start()
        thread.join()

    assert listed(target) == []


def test_a_context_manager_made_of_a_generator_is_listed_by_its_name(
    library: Path, monkeypatch: pytest.MonkeyPatch
):
    (library / "keeping.py").write_text(
        "import contextlib, os\n"
        "@contextlib.contextmanager\n"
        "def kept():\n"
        "    os.mkdir('d')\n"
        "    yield\n"
    )
    monkeypatch.syspath_prepend(library)

    keep = running("import keeping", "with keeping.kept(): pass")

    assert listed(keep) == ["keeping.kept('d') at app.py:5 in run"]


def test_a_run_that_calls_nothing_patched_says_what_it_called():
    save = running("Path('b').write_text('x')", "os.unlink('b')")

    with pytest.raises(NoCallToFailError) as none_given:
        next(run(save, []))
    with pytest.raises(NoCallToFailError) as another_given:
        next(run(save, [SEND]))
    with pytest.raises(NoCallToFailError) as nothing_called:
        next(run(lambda: None, [SEND]))

    called = (
        " It called these:"
        "\n  Path.write_text('b') at app.py:4 in run"
        "\n  os.unlink('b') at app.py:5 in run"
    )
    assert str(none_given.value).endswith(called)
    assert str(another_given.value).endswith(called)
    assert "It called these" not in str(nothing_called.value)


def test_pytest_lists_the_first_of_them_for_a_test_that_passes(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        """
from pathlib import Path
from types import SimpleNamespace

from footfault import Failure, Patch, run

api = SimpleNamespace(send=lambda: None)


def save():
    try:
        api.send()
    except OSError:
        pass
    Path("a").touch()
    Path("a").chmod(0o600)
    Path("a").rename("b")
    Path("b").unlink()
    Path("c").mkdir(exist_ok=True)


def test_save():
    for result in run(save, [Patch(api.send, failures=[Failure(OSError)])]):
        pass
"""
    )

    shown = pytester.runpytest_inprocess("-v").stdout.str()

    assert (
        "2 runs, failing SimpleNamespace.send x1; not patched: Path.touch"
        " at test_pytest_lists_the_first_of_them_for_a_test_that_passes.py:14 in save,"
    ) in shown
    assert shown.count(" in save") == 3
    assert ", 2 more" in shown


def test_files_read_to_measure_coverage_are_left_out(pytester: pytest.Pytester):
    pytester.makepyfile(
        app="""
from pathlib import Path
from types import SimpleNamespace

api = SimpleNamespace(send=lambda: None)


def save(twice=False):
    try:
        api.send()
    except OSError:
        pass
    if twice:
        api.send()
    Path("a").touch()
""",
        test_app="""
import app
from footfault import Failure, Patch, run


def test_save():
    for result in run(app.save, [Patch(app.api.send, failures=[Failure(OSError)])]):
        pass
""",
    )

    # Coverage reads a file the first time one of its branches is taken.
    shown = pytester.runpytest_subprocess("-v", "--cov=app", "--cov-branch")

    shown.assert_outcomes(passed=1)
    beyond = re.findall("not patched: .*", shown.stdout.str())
    assert beyond == ["not patched: Path.touch at app.py:14 in save"]
