"""Which functions do more than build what they return, and which no test runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from footfault._effects import files_in, functions

pytest_plugins = ["pytester"]

# What the functions below use. They are only read, and never run.
SETTING = """
import datetime, json, logging, os, random, re, time, uuid
from datetime import datetime as dt

class Loud:
    def __init__(self): print("x")
class Quiet:
    def __init__(self, a): self.a = a
class P:
    @property
    def size(self): return open("x").read()
def noisy(f):
    print("x"); return f
def tracing(f):
    def g(*a):
        print(a); return f(*a)
    return g
def i_loud(m): print(m); return ""
LOG = logging.getLogger("a")
PAT = re.compile("a")
"""

DOING_MORE = """
def i_alias(items):
    xs = items
    xs.append(1)
def i_loop_attr(users):
    for u in users:
        u.active = False
def i_attr(arg):
    x = arg.items_
    x.append(1)
def i_elem(arg):
    x = arg[0]
    x["a"] = 1
def i_unpack(arg):
    a, b = arg
    a.append(b)
def i_shallow(arg):
    xs = list(arg)
    xs[0]["a"] = 1
def i_shallow_loop(arg):
    for x in list(arg):
        x["a"] = 1
def i_comp(arg):
    xs = [x for x in arg]
    xs[0].append(1)
def i_literal(arg):
    d = {"a": arg}
    d["a"].append(1)
def i_method(o): return o.launch()
def i_get_then_change(d):
    d.get("a").append(1)
def i_with(p):
    with p as f: return f
def i_now(): return datetime.datetime.now()
def i_now2(): return dt.now()
def i_today(): return datetime.date.today()
def i_exists(p): return os.path.exists(p)
def i_uuid4(): return uuid.uuid4()
def i_random(): return random.random()
def i_time(): return time.time()
def i_log(): logging.info("x")
def i_environ(): return os.environ["A"]
def i_eval(s): return eval(s)
def i_init(): return Loud()
def i_prop(p: P): return p.size
@tracing
def i_decorated(a): return a + 1
def i_callback(f): return f()
def i_map_print(xs): return list(map(print, xs))
def i_key(xs): return sorted(xs, key=lambda x: print(x))
def i_ref(xs): return re.sub("a", i_loud, xs)
def i_iter(it): return next(it)
def i_del(d): del d["a"]
def i_aug(xs): xs += [1]
def i_ioexc(x): x.sort()
def i_logger(): LOG.info("x")
async def i_async(a): return a
def i_global():
    global COUNT
    COUNT = 1
def i_unknown_library(a):
    import elsewhere
    return elsewhere.total(a)
class Kept:
    def __init__(self): self.items = []
    def i_add(self, a): self.items.append(a)
    def i_all(self): return list(self.items)
    def i_first(self): return self.i_all()[0]
class Keeping(Kept):
    def i_last(self): return self.items[-1]
    def i_again(self, a): return super().i_add(a)
SEEN = {}
def i_remember(a): SEEN[a] = True
def i_known(a): return a in SEEN
def i_around(a): return i_back(a)
def i_back(a): return i_around(a) if a else print(a)
"""

BUILDING = """
def p_strip(n): return n.strip()
def p_new(a):
    xs = []
    xs.append(a)
    return xs
def p_copy(a):
    xs = list(a); xs.append(1); return xs
def p_iso(s): return datetime.datetime.fromisoformat(s)
def p_join(a): return os.path.join(a, "b")
def p_uuid(s): return uuid.UUID(s)
def p_json(s): return json.loads(s)
def p_quiet(a): return Quiet(a)
def p_total(n):
    t = 0
    for x in n: t += x
    return t
def p_pat(x): return PAT.sub("b", x)
def p_nested(rows):
    found = {}
    for name, value in rows:
        found.setdefault(name, []).append(value)
    return found
def p_around(a): return p_back(a)
def p_back(a): return p_around(a) if a else 1
def p_table(a): return TABLE[a]
TABLE = {"a": 1}
class Fixed:
    def __init__(self, a): self.a = a
    def p_double(self): return self.a * 2
    def p_more(self): return self.p_double() + 1
"""


def effects(text: str, folder: Path) -> dict[str, str | None]:
    path = folder / "code.py"
    path.write_text(text)
    found = functions([path], root=folder)
    return {each.name.rpartition(".")[2]: each.effect for each in found}


def test_what_does_more_than_build_its_result_is_told_from_what_does_not(
    tmp_path: Path,
):
    found = effects(SETTING + DOING_MORE + BUILDING, tmp_path)

    judged = {name: found[name] for name in found if name.startswith(("i_", "p_"))}
    assert len(judged) > 60
    assert [name for name, effect in judged.items() if effect is None] == [
        name for name in judged if name.startswith("p_")
    ]


@pytest.mark.parametrize(
    ("body", "effect"),
    [
        ("async def it(): pass", None),
        ("async def it(): return 1", "is async"),
        ("def it(xs): xs.append(1)", "may change xs"),
        ("def it(a): a.b.c = 1", "may change a.b.c"),
        ("def it(a): print(a)", "calls print"),
        ("def it(f): return f()", "calls f, which it is given"),
        ("def it(a): return a.launch()", "calls a.launch, which nothing is known of"),
        (
            "def it(): return inner()\ndef inner(): print()",
            "calls inner, which calls print",
        ),
        ("import time\ndef it(): return time.time()", "uses time.time"),
        ("import os\ndef it(p): return os.path.exists(p)", "calls os.path.exists"),
    ],
)
def test_the_effect_is_said(body: str, effect: str | None, tmp_path: Path):
    assert effects(body, tmp_path).get("it") == effect


def test_what_another_file_does_is_followed_however_it_is_imported(tmp_path: Path):
    package = tmp_path / "src" / "shop"
    (package / "deep").mkdir(parents=True)
    for name, text in {
        "__init__.py": "from .store import save",
        "store.py": "def save(a): print(a)\ndef total(a): return sum(a)\nSEEN = []",
        "deep/__init__.py": "",
        "deep/uses.py": """
import shop
import shop.store
import shop.store as kept
from shop import save
from shop.store import SEEN, total
from .. import store
from ..store import save as put
def a(x): save(x)
def b(x): shop.save(x)
def c(x): shop.store.save(x)
def d(x): kept.save(x)
def e(x): store.save(x)
def f(x): put(x)
def g(x): SEEN.append(x)
def h(): return SEEN[0]
def p(x): return total(x) + shop.store.total(x) + store.total(x)
""",
    }.items():
        (package / name).write_text(text)

    found = functions(files_in(tmp_path / "src"), root=tmp_path)

    there = {each.name: each.effect for each in found if each.path.name == "uses.py"}
    assert [name for name, effect in there.items() if effect is None] == ["p"]
    assert len(there) == 9


def test_what_is_said_to_be_pure_is_taken_to_be(tmp_path: Path):
    path = tmp_path / "shop.py"
    path.write_text(
        "import yarl, httpx\n"
        "def join(a): return yarl.URL(a)\n"
        "def get(a): return httpx.get(a)\n"
        "def each(f): return f()\n"
        "def all(f): return each(f)\n"
    )

    found = functions([path], root=tmp_path, pure=["yarl", "shop.each"])

    assert [each.name for each in found if each.effect is not None] == ["get"]


def test_files_in_hidden_folders_and_of_libraries_are_left_out(tmp_path: Path):
    for name in ("a.py", "b/c.py", ".venv/d.py", "node_modules/e.py", "f.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("")

    assert files_in(tmp_path) == [tmp_path / "a.py", tmp_path / "b" / "c.py"]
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
