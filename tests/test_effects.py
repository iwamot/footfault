"""Reading the files of the code, and listing the functions that no test runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from footfault import Failure, Patch, run
from footfault._effects_service import _read, files_in, functions_in

pytest_plugins = ["pytester"]


def write(folder: Path) -> list[Path]:
    """A package in a folder that is none, and a file beside it."""
    texts = {
        "src/shop/__init__.py": "",
        "src/shop/reply.py": "def send(a): print(a)",
        "use.py": "from shop.reply import send\ndef go(a): send(a)",
    }
    for name, text in texts.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    return [folder / name for name in texts]


UNREADABLE = [
    Failure(PermissionError),
    Failure(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")),
]


def test_a_file_is_read_with_where_it_is_or_the_failure_is_told(tmp_path: Path):
    _, path, _ = write(tmp_path)
    patches = [Patch(Path.read_text, failures=UNREADABLE)]
    for result in run(_read, patches, args=[path, tmp_path]):
        if result.failures():
            assert result.raised is not None
            continue
        read = result.return_value
        assert (read.name, read.path) == ("src.shop.reply", path)
        assert read.packages == (False, False, True)
        assert read.text == "def send(a): print(a)"


def test_functions_are_told_of_every_file_or_of_none(tmp_path: Path):
    paths = write(tmp_path)
    patches = [Patch(Path.read_text, failures=UNREADABLE)]
    for result in run(functions_in, patches, args=[paths], kwargs={"root": tmp_path}):
        if result.failures():
            assert result.raised is not None
            continue
        assert [(each.name, each.effect) for each in result.return_value] == [
            ("send", "calls print"),
            ("go", "calls send, which calls print"),
        ]


def test_files_in_hidden_folders_and_of_libraries_are_left_out(tmp_path: Path):
    for name in ("a.py", "b/c.py", ".venv/d.py", "node_modules/e.py", "f.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("")
    patches = [Patch(Path.rglob, failures=[Failure(PermissionError)])]

    for result in run(files_in, patches, args=[tmp_path]):
        if result.failures():
            assert result.raised is not None
        else:
            assert result.return_value == [tmp_path / "a.py", tmp_path / "b" / "c.py"]
    assert files_in(tmp_path / "f.txt") == [tmp_path / "f.txt"]


SHOP = """
import functools


def kept(work):
    @functools.wraps(work)
    def keeping(*args):
        return work(*args)
    return keeping


class Store:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


def total(items):
    return sum(items)


def save(store, item):
    store.put(item)


@kept
def send(store, item):
    store.put(item)


def drop(store):
    store.put(None)


def wrapped(store):
    store.put(None)
"""
SHOP_TEST = """
import functools

import pytest

import shop
from footfault import Failure, Patch, run


@pytest.mark.parametrize("target", [shop.save, functools.partial(shop.send)])
def test_it(target):
    store = shop.Store()
    failures = [Failure(OSError)]
    for result in run(target, [Patch(store.put, failures=failures)], args=[store, 1]):
        assert (result.raised is None) == (not result.failures())


def test_wrapped():
    store = shop.Store()
    for _ in run(lambda: shop.wrapped(store), [Patch(store.put)]):
        pass
"""


@pytest.mark.parametrize("options", [[], ["-n", "2"]])
def test_pytest_lists_the_functions_that_no_test_gave_to_run(
    options: list[str], pytester: pytest.Pytester
):
    pytester.makepyfile(shop=SHOP, test_shop=SHOP_TEST)

    shown = pytester.runpytest_subprocess("--footfault-untested", "shop.py", *options)

    shown.assert_outcomes(passed=3)
    said = [line for line in shown.stdout.lines if line.startswith("shop.py:")]
    assert said == [
        "shop.py:4 kept: calls work, which it is given",
        "shop.py:15 Store.put: may change self.items",
        "shop.py:32 drop: calls Store.put, which may change self.items",
        "shop.py:36 wrapped: calls Store.put, which may change self.items",
    ]
    shown.stdout.fnmatch_lines(
        ["4 of the 6 functions that do more than build what they return are the*"]
    )


def test_what_the_settings_say_is_pure_is_not_listed(pytester: pytest.Pytester):
    pytester.makepyfile(shop=SHOP)
    pytester.makeini("[pytest]\nfootfault_pure =\n    shop.Store.put\n    shop.kept\n")

    shown = pytester.runpytest_inprocess("--footfault-untested", "shop.py")

    assert not [line for line in shown.stdout.lines if line.startswith("shop.py:")]


def test_a_source_that_is_not_there_is_refused(pytester: pytest.Pytester):
    refused = pytester.runpytest_inprocess("--footfault-untested", "none")

    assert refused.ret == pytest.ExitCode.USAGE_ERROR
    refused.stderr.fnmatch_lines(["*there is no file or folder *none"])
