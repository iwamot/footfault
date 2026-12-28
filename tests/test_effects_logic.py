"""Telling what a function does from its text, one step of it at a time."""

from __future__ import annotations

import ast
import textwrap
from itertools import combinations, permutations, product
from pathlib import Path

import pytest

from footfault._effects_logic import (
    Function,
    Source,
    _arguments,
    _attribute_of_self,
    _base,
    _bases,
    _bound,
    _by_name,
    _cannot_change,
    _changed,
    _changed_variables,
    _Code,
    _code,
    _defined,
    _does,
    _dotted,
    _given,
    _held,
    _importable,
    _imported,
    _is_property,
    _is_stub,
    _known_as,
    _locals,
    _member,
    _module,
    _nodes,
    _Reading,
    _reading,
    _spread,
    _state,
    _with_bases,
    functions,
    without_a_test,
)


def source(name: str, text: str = "", packages: int = 0) -> Source:
    """A file below the root, of which the last `packages` folders are packages."""
    path = Path("/root", *name.split("/"))
    parts = path.relative_to("/root").with_suffix("").parts
    parts = parts[:-1] if parts[-1] == "__init__" else parts
    inside = tuple(at >= len(parts) - packages for at in range(len(parts)))
    return Source(path, parts, inside, textwrap.dedent(text))


def code(text: str, *others: Source, pure: tuple[str, ...] = ()) -> _Code:
    return _code([source("shop.py", text), *others], pure)


def reading(text: str, name: str = "it", *others: Source) -> _Reading:
    """The function `name` of a file, read."""
    of = code(text, *others)
    return _reading(of, of.definitions["shop", name])


def expression(text: str) -> ast.expr:
    return ast.parse(text, mode="eval").body


def function(text: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    node = ast.parse(textwrap.dedent(text)).body[0]
    assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    return node


def shown(nodes: object) -> list[str]:
    assert isinstance(nodes, list)
    return [ast.unparse(each) for each in nodes]


# What a file is, and what the names in it are.


def test_nodes_are_all_but_those_of_annotations():
    parts = ["x = 1", "print(x)", "[y for y in x]", "def g(b=x): return b"]
    for body in permutations(parts, 2):
        plain = ast.parse("def f(a, *c):\n " + "\n ".join(body))
        typed = ast.parse("def f(a: A.B, *c: C) -> D:\n " + "\n ".join(body))
        assert [type(each) for each in _nodes(plain)] == [
            type(each) for each in _nodes(typed)
        ]
        assert {id(each) for each in _nodes(plain)} == {
            id(each) for each in ast.walk(plain)
        }
        names = {each.id for each in _nodes(typed) if isinstance(each, ast.Name)}
        assert not names & set("ABCD")


STEPS = {".b": "b", "[0]": None, "(1)": None, ".c": "c", "[x.y]": None}


def test_an_expression_is_followed_to_the_name_it_starts_from():
    for first in ("a", "self", "(1)", "[a]"):
        for length in range(4):
            for steps in product(STEPS, repeat=length):
                node = expression(first + "".join(steps))
                name = first if first.isidentifier() else None
                attributes = [STEPS[step] for step in steps if STEPS[step]]
                only = all(STEPS[step] for step in steps)

                assert _base(node) == name
                assert _dotted(node) == (
                    (name, attributes) if name is not None and only else None
                )
                assert _attribute_of_self(node) == (
                    attributes[0] if name == "self" and attributes else None
                )


def test_changed_are_the_objects_that_are_written_into():
    changing = {
        "a.b = 1": ["a"],
        "a.b.c = 1": ["a.b"],
        "a[0] = 1": ["a"],
        "a[b.c], x = 1, 2": ["a"],
        "a = b.c = 1": ["b"],
        "a.b += 1": ["a"],
        "a.b: int = 1": ["a"],
        "del a[0], b.c": ["a", "b"],
        "for a.b in c: pass": ["a"],
        "a.b.append(1)": ["a.b"],
        "a().sort()": ["a()"],
        "[1 for a[0] in b]": ["a"],
        "a = 1": [],
        "a.b: int": [],
        "a.count(1)": [],
        "append(a)": [],
        "del a": [],
        "a += [1]": [],
        "print(a.b, a[0])": [],
    }
    for one, two in product(changing, repeat=2):
        nodes = [*ast.walk(ast.parse(one)), *ast.walk(ast.parse(two))]
        assert shown(list(_changed(nodes))) == changing[one] + changing[two]


def test_a_stub_has_nothing_to_run():
    nothing, something = ["pass", "...", "'said'", "1"], ["return", "x = 1", "f()"]
    for first, second in product(nothing + something, repeat=2):
        node = function(f"def f():\n {first}\n {second}")
        assert _is_stub(node) == (first in nothing and second in nothing)


def test_arguments_and_locals_are_all_the_names_a_function_gives():
    body = {
        "x = 1": {"x"},
        "x, (y, *z) = v": {"x", "y", "z"},
        "for i in v: pass": {"i"},
        "[j for j in v]": {"j"},
        "with v as w: pass": {"w"},
        "(n := 1)": {"n"},
        "def g(h): k = 1": {"g", "k"},
        "class G: pass": {"G"},
        "try: pass\n except E as e2: pass": {"e2"},
        "match v:\n  case [m, *r]: pass": {"m", "r"},
        "match v:\n  case {'a': 1, **q}: pass": {"q"},
        "v.x = 1": set(),
        "print(v)": set(),
        "global t": set(),
    }
    for one, two in product(body, repeat=2):
        node = function(f"def f(v):\n {one}\n {two}")
        assert _locals(node, list(_nodes(node))) == body[one] | body[two]
    for one, two in combinations(["a", "b: int", "e=1"], 2):
        node = function(f"def f({one}, {two}, *c: str, k: X = 1, **d): lambda z: z")
        found = _arguments(list(_nodes(node)))
        names = [each.partition(":")[0].partition("=")[0] for each in (one, two)]
        assert set(found) == {*names, "c", "k", "d", "z"}
        assert {name for name, said in found.items() if said is not None} == {
            "c",
            "k",
            *({"b"} & set(names)),
        }


def test_a_file_can_be_imported_from_every_folder_that_is_no_package():
    parts = ("src", "shop", "json", "reply")
    for length in range(len(parts) + 1):
        for packages in product([False, True], repeat=length):
            names = _importable(parts[:length], packages)
            for at in range(length):
                name = ".".join(parts[at:length])
                # `json.reply` would be of the json that Python has.
                assert (name in names) == (not packages[at] and parts[at] != "json")
            assert len(names) == len(set(names)) <= length


def test_of_two_files_with_one_name_the_first_is_known_by_it():
    files = [source("a/shop.py"), source("b/shop.py"), source("b/c/shop.py")]
    for order in permutations(files):
        known = _known_as(order)
        assert known["shop"] == order[0].name
        assert {known[each.name] for each in files} == {each.name for each in files}
        assert known["c.shop"] == "b.c.shop"


def test_an_imported_name_is_told_by_where_it_is_from():
    importing = {
        "import os": {"os": ("os", None)},
        "import os.path": {"os": ("os", None)},
        "import os.path as p": {"p": ("os.path", None)},
        "from os import path, sep as s": {"path": ("os", "path"), "s": ("os", "sep")},
        "from kept import x": {"x": ("src.kept", "x")},
        "from . import y": {"y": ("shop.deep", "y")},
        "from .store import z": {"z": ("shop.deep.store", "z")},
        "from .. import v": {"v": ("shop", "v")},
        "from ..store import w": {"w": ("shop.store", "w")},
        "x = 1": {},
    }
    for one, two in product(importing, repeat=2):
        # It counts wherever it is written, and the later one holds.
        tree = ast.parse(f"{one}\ndef f():\n {two}")
        found = _imported(tree, ("shop", "deep"), {"kept": "src.kept"})
        assert found == importing[one] | importing[two]


def test_a_variable_holds_what_it_was_given_last():
    giving = {
        "a = 1": {"a": "1"},
        "a = b = 2": {"a": "2", "b": "2"},
        "c: int = 3": {"c": "3"},
        "d: int": {},
        "e.f = 4": {},
        "def g(): h = 5": {},
    }
    for one, two in product(giving, repeat=2):
        found = _held(ast.parse(f"{one}\n{two}"))
        assert {name: ast.unparse(each) for name, each in found.items()} == (
            giving[one] | giving[two]
        )


@pytest.mark.parametrize(
    ("name", "package"),
    [("a/shop.py", "a"), ("a/shop/__init__.py", "a.shop"), ("__init__.py", "")],
)
def test_a_module_starts_its_relative_imports_from_its_package(name: str, package: str):
    of = source(name, "from .store import save\nLOG = 1\n")
    module = _module(of, {})
    assert (module.name, module.path) == (of.name, of.path)
    assert module.imported == {"save": (f"{package}.store".strip("."), "save")}
    assert list(module.held) == ["LOG"]


CLASSES = """
def f(): return 1
class A(B, C):
    def __init__(self): self.a = 1
    @property
    def size(self): return 1
    @size.setter
    def size(self, to): self.b.c = to
    def stub(self): ...
    def go(self): self.items[0].append(1)
class B(D):
    def go(self): return 1
    def rest(self): del self.d
class D(A):
    @cached_property
    def kept(self): return self.e
    def last(self): return 1
"""


def test_defined_is_everything_at_the_top_and_in_its_classes():
    of = _module(source("shop.py", CLASSES + "if x:\n def hidden(): pass"), {})
    found = [(key[1], each.owner) for key, each in _defined(of)]
    assert found == [
        ("f", None),
        ("A", None),
        *((f"A.{name}", "A") for name in ("__init__", "size", "size", "stub", "go")),
        ("B", None),
        *((f"B.{name}", "B") for name in ("go", "rest")),
        ("D", None),
        *((f"D.{name}", "D") for name in ("kept", "last")),
    ]


def test_a_property_is_told_by_what_decorates_it():
    decorators = {
        "@property": True,
        "@cached_property": True,
        "@functools.cached_property": True,
        "@property.kept": False,
        "@x.setter": False,
        "@kept": False,
    }
    for one, two in product(decorators, repeat=2):
        node = function(f"{one}\n{two}\ndef f(self): return 1")
        assert _is_property(node) == (decorators[one] or decorators[two])
    assert not _is_property(function("def property(self): return 1"))


def test_methods_and_properties_are_found_by_their_own_names():
    defined = list(_defined(_module(source("shop.py", CLASSES), {})))
    methods = _by_name(defined, properties=False)
    properties = _by_name(defined, properties=True)
    assert methods["go"] == [("shop", "A.go"), ("shop", "B.go")]
    # What sets a property is a method, and the one with no body is neither.
    assert set(methods) == {"__init__", "size", "go", "rest", "last"}
    assert properties == {"size": [("shop", "A.size")], "kept": [("shop", "D.kept")]}


def test_a_variable_that_a_function_changes_is_found_where_it_is_from():
    changing = {
        "SEEN.append(1)": {("shop", "SEEN")},
        "SEEN['a'] = 1": {("shop", "SEEN")},
        "global COUNT; COUNT = 1": {("shop", "COUNT")},
        "kept.items.clear()": {("store", "ITEMS")},
        "os.environ['a'] = 1": set(),
        "a.append(1)": set(),
        "x = []; x.append(SEEN)": set(),
        "print(SEEN)": set(),
    }
    for one, two in product(changing, repeat=2):
        text = f"""
            import os
            from store import ITEMS as kept
            SEEN.append(0)
            def f(a): {one}
            class C:
                def g(self, a): {two}
        """
        of = _module(source("shop.py", text), {})
        assert set(_changed_variables(of)) == changing[one] | changing[two]


def test_the_classes_of_a_class_are_met_once_and_the_nearest_first():
    definitions = code("from other import C\n" + CLASSES).definitions
    assert list(_bases(definitions, ("shop", "A"))) == [
        ("shop", "B"),
        ("other", "C"),
    ]
    assert list(_bases(definitions, ("shop", "f"))) == []
    # A, B and D are made from one another.
    for first, order in {"A": "ABD", "B": "BDA", "D": "DAB"}.items():
        met = [name for _, name in _with_bases(definitions, ("shop", first))]
        assert met == list(order)
    assert list(_with_bases(definitions, ("other", "C"))) == []


def test_a_class_is_found_however_its_base_is_written():
    files = [source("lib/kept/store.py", "class Base: pass"), source("lib/other.py")]
    base = ("lib.kept.store", "Base")
    for text, found in {
        "from kept.store import Base\nclass A(Base): pass": base,
        "from kept.store import Base as B\nclass A(B): pass": base,
        "from kept import store\nclass A(store.Base): pass": base,
        "from lib.kept import store as s\nclass A(s.Base): pass": base,
        "import kept.store\nclass A(kept.store.Base): pass": base,
        "import kept.store as s\nclass A(s.Base[int]): pass": base,
        "import httpx\nclass A(httpx.Client): pass": ("httpx", "Client"),
        "import a.b\nclass A(a.b.C[int]): pass": ("a.b", "C"),
        "import collections as c\nclass A(c.namedtuple('A', 'x')): pass": (
            "collections",
            "namedtuple",
        ),
        "class Base: pass\nclass A(Base): pass": ("shop", "Base"),
        "class Base:\n class In: pass\nclass A(Base.In): pass": ("shop", "Base"),
        "from kept.store import Base\nclass A(Base.In): pass": base,
    }.items():
        of = _code([source("shop.py", text), *files], ())
        assert list(_bases(of.definitions, ("shop", "A"))) == [found], text
    assert not list(
        _bases(code("class A(made[0]().B): pass").definitions, ("shop", "A"))
    )


def test_a_member_is_that_of_the_nearest_class():
    definitions = code(CLASSES).definitions
    where = {
        "go": {"A": "A.go", "B": "B.go", "D": "A.go"},
        "last": dict.fromkeys("ABD", "D.last"),
        "size": dict.fromkeys("ABD", "A.size"),
        "none": dict.fromkeys("ABD"),
    }
    for name, by_class in where.items():
        for owner, member in by_class.items():
            found = _member(definitions, ("shop", owner), name)
            assert found == (None if member is None else ("shop", member))


def test_the_state_is_what_methods_change_after_the_object_is_made():
    changing = {
        "self.a = 1": {"a"},
        "self.b.c = 1": {"b"},
        "self.d[0].append(1)": {"d"},
        "del self.e": {"e"},
        "self.f += 1": {"f"},
        "self.g.count(1)": set(),
        "x = self.h": set(),
        "other.i = 1": set(),
    }
    for one, two in product(changing, repeat=2):
        for making in ("__init__", "__new__", "__post_init__"):
            definitions = code(f"""
                class Base:
                    def go(self): {one}
                class Made(Base):
                    def {making}(self): self.z = 1
                    def on(self): {two}
            """).definitions
            assert _state(definitions, ("shop", "Base")) == changing[one]
            assert (
                _state(definitions, ("shop", "Made")) == changing[one] | changing[two]
            )


def test_the_code_is_the_same_in_whatever_order_the_files_are_given():
    files = [
        source("shop.py", CLASSES + "SEEN = []"),
        source("lib/store.py", "from shop import SEEN\ndef put(a): SEEN.append(a)"),
        source("lib/uses.py", "import store\nclass E:\n def go(self): return 1"),
    ]
    for order in permutations(files):
        found = _code(order, ["yarl"])
        assert list(found.modules) == ["lib.store", "lib.uses", "shop"]
        assert found.known_as["store"] == "lib.store"
        assert found.shared == {("shop", "SEEN")}
        assert set(found.states) == {("lib.uses", "E")} | {("shop", x) for x in "ABD"}
        assert found.methods["go"] == [
            ("lib.uses", "E.go"),
            ("shop", "A.go"),
            ("shop", "B.go"),
        ]
        assert found.pure == ["yarl"]
        # Of what is there twice, the later holds, as when it is run.
        size = found.definitions["shop", "A.size"].node
        assert list(_arguments(_nodes(size))) == ["self", "to"]


# What using a name does.


def test_what_is_said_to_be_pure_is_so_with_all_within_it():
    names = ["yarl", "yarl.URL", "yarl.URL.join", "yarlish", "url", "shop.each"]
    for said in names:
        of = code("", pure=(said,))
        for name in names:
            within = name == said or name.startswith(f"{said}.")
            assert of.is_said_pure(name) == within
        assert not code("").is_said_pure(said)


def test_the_names_of_a_function_are_all_it_can_be_imported_as():
    of = code("", source("src/lib/store.py", packages=1), source("src/lib/other.py"))
    assert set(of.names_of(("src.lib.store", "put"))) == {
        "src.lib.store.put",
        "lib.store.put",
    }
    assert list(of.names_of(("elsewhere", "put"))) == []


def test_a_name_is_followed_to_what_it_does():
    of = code(
        """
        import os, kept.store as store
        from kept.store import put, SEEN as seen
        TOTAL = 1
        def go(): SEEN.append(1)
        """,
        source("kept/store.py", "SEEN = []\ndef put(a): SEEN.append(a)"),
        pure=("yarl",),
    )
    put = ("kept.store", "put")
    modules = {"yarl", "json", "packaging", "packaging.version", "datetime", "os"}
    modules |= {"os.path", "httpx", "shop", "store", "kept.store"}
    for path, does in {
        "yarl.URL": None,
        "json.loads": None,
        "packaging.version.parse": None,
        "json.load": "calls json.load",
        "datetime.datetime.now": "calls datetime.datetime.now",
        "os.path.join": None,
        "os.path.exists": "calls os.path.exists",
        "os.remove": "uses os.remove",
        "httpx.get": "uses httpx.get",
        "shop": None,
        "shop.go": ("shop", "go"),
        "shop.TOTAL": None,
        "shop.put": put,
        "shop.store.put": put,
        "shop.store.SEEN": "reads SEEN, which can change",
        "shop.seen": "reads SEEN, which can change",
        "shop.os.remove": "uses os.remove",
        "shop.nothing": None,
        "store.put": put,
        "kept.store.put": put,
    }.items():
        # It is one and the same from whichever module the path starts.
        parts = path.split(".")
        for at in range(1, len(parts) + 1):
            if (start := ".".join(parts[:at])) in modules:
                assert of.reach(start, parts[at:]) == does


# What one function does.


def test_every_name_is_given_its_part_of_the_value():
    pairs = {
        ("a", "x"): [("a", "x")],
        ("(a, b)", "(x, y)"): [("a", "x"), ("b", "y")],
        ("[a, b]", "x"): [("a", "*x"), ("b", "*x")],
        ("(a, *b)", "x"): [("a", "*x"), ("b", "*x")],
        ("(a, b)", "(x, y, z)"): [("a", "*(x, y, z)"), ("b", "*(x, y, z)")],
        ("(a, b.c)", "(x, y)"): [("a", "x")],
        ("a[0]", "x"): [],
    }
    for (target, value), given in pairs.items():
        bound = _bound(expression(target), expression(value))
        assert [(name, ast.unparse(part)) for name, part in bound] == given
    for (one, x), (two, y) in product(pairs, repeat=2):
        both = _bound(expression(f"({one}, {two})"), expression(f"({x}, {y})"))
        assert [(name, ast.unparse(part)) for name, part in both] == (
            pairs[one, x] + pairs[two, y]
        )


def test_a_name_keeps_all_it_was_given_in_order():
    giving = {
        "a = x": {"a": ["x"]},
        "a = b = x": {"a": ["x"], "b": ["x"]},
        "a: int = y": {"a": ["y"]},
        "a: int": {},
        "(a := z)": {"a": ["z"]},
        "for a in x: pass": {"a": ["*x"]},
        "[a for b in x]": {"b": ["*x"]},
        "with x as a, y: pass": {"a": ["x"]},
        "a.b = x": {},
        "a += x": {},
    }
    for one, two in product(giving, repeat=2):
        nodes = [*ast.walk(ast.parse(one)), *ast.walk(ast.parse(two))]
        found = {name: shown(parts) for name, parts in _given(nodes).items()}
        assert found == {
            name: giving[one].get(name, []) + giving[two].get(name, [])
            for name in giving[one] | giving[two]
        }


def test_what_a_method_makes_is_its_own_and_no_argument():
    for name in ("__init__", "__new__", "__post_init__", "go"):
        for first in ("self", "cls"):
            for typed in ("", ": Self"):
                read = reading(
                    f"class C:\n def {name}({first}{typed}, a): a.b = 1; {first} = a",
                    f"C.{name}",
                )
                making = name != "go"
                assert read.builds_self == making
                assert read.owner == ("shop", "C")
                assert (first in read.arguments) == (not making)
                assert "a" in read.arguments
                new = ["None"] if making and not typed else []
                assert shown(list(read.given[first])) == [*new, "a"]
                for child, parent in read.parents.items():
                    assert child in list(ast.iter_child_nodes(parent))


# Values a name may be given, with how many levels of each are made in the function:
# `list(a)` is a new one, which holds what `a` does.
ALL = 9
MADE = {
    "1": ALL,
    "f'{a}'": ALL,
    "a == b": ALL,
    "[]": ALL,
    "[1, {}]": ALL,
    "a": 0,
    "a.b": 0,
    "a[0]": 0,
    "a.launch()": 0,
    "[a]": 1,
    "(1, a)": 1,
    "{a}": 1,
    "{'k': a}": 1,
    "[[a]]": 2,
    "[*a]": 1,
    "{**a}": 1,
    "[x for x in a]": 1,
    "[[x] for x in a]": 2,
    "{k: [a] for k in b}": 2,
    "a + b": 1,
    "[1] + [2]": ALL,
    "list(a)": 1,
    "sorted([[1]])": ALL,
    "a.copy()": 1,
    "deepcopy(a)": ALL,
    "a.split()": ALL,
    "zip(a)": 2,
    "a.items()": 2,
    "a.keys()": 1,
    "Thing(a)": 1,
    "made(a)": 0,
    "lambda: 1": 0,
}


def test_what_is_made_in_the_function_is_new_as_deep_as_it_was_made():
    for text, levels in MADE.items():
        read = reading("def it(a, b): pass")
        for deep in range(4):
            assert read._is_new(expression(text), deep) == (deep < levels), text


def test_a_choice_is_as_new_as_the_least_of_what_is_chosen_from():
    read = reading("def it(a, b): pass")
    for (one, x), (two, y) in product(MADE.items(), repeat=2):
        for deep in range(3):
            for text in (f"({one}) if a else ({two})", f"({one}) or ({two})"):
                assert read._is_new(expression(text), deep) == (deep < min(x, y))
            # A level down in what holds both.
            held = f"[({one}), ({two})]"
            assert read._is_new(expression(held), deep) == (deep < 1 + min(x, y))
            assert read._is_new(expression(f"{held}[0]"), deep) == (deep < min(x, y))


def test_a_name_is_as_new_as_all_it_was_given():
    for (one, x), (two, y) in product(MADE.items(), repeat=2):
        read = reading(f"def it(a, b):\n n = {one}\n n = {two}")
        for deep in range(3):
            assert read._is_new_name("n", deep, frozenset()) == (deep < min(x, y))
    read = reading("def it(a):\n n = n + [1]\n for m in [[a]]: pass")
    assert read._is_new_name("n", 0, frozenset())
    assert read._is_new_name("m", 0, frozenset())
    assert not read._is_new_name("m", 1, frozenset())
    assert not read._is_new_name("a", 0, frozenset())
    assert not read._is_new_name("elsewhere", 0, frozenset())


def test_a_name_that_is_given_what_it_holds_is_as_new_as_all_of_it():
    steps = ["n = n[0]", "n = n.next", "n = n.setdefault(k, {})", "[n] = n"]
    for start, new in {"[]": True, "[[1]]": True, "[a]": False, "a": False}.items():
        for one, two in product(steps, repeat=2):
            read = reading(f"def it(a, k):\n n = {start}\n {one}\n {two}")
            for deep in range(3):
                assert read._is_new_name("n", deep, frozenset()) == new


def test_what_is_put_into_a_new_object_is_held_by_it():
    putting = {
        "n.append(V)": True,
        "n.add(V)": True,
        "n.insert(0, V)": True,
        "n.setdefault(1, V)": True,
        "n.extend([V])": True,
        "n[0] = V": True,
        "n.at = V": True,
        "m.append(V)": False,
        "n.count(V)": False,
        "n.m.append(V)": False,
    }
    for put, there in putting.items():
        for value, levels in MADE.items():
            read = reading(f"def it(a, b):\n n = []\n {put.replace('V', f'({value})')}")
            assert len(list(read._put_in("n"))) == there
            for deep in range(1, 3):
                new = not there or deep - 1 < levels
                assert read._is_new_name("n", deep, frozenset()) == new, (put, value)


def test_a_call_gives_something_new_by_what_is_called():
    calls = {
        "set(a)": 1,
        "set([1])": ALL,
        "copy.copy(a)": 1,
        "defaultdict(list)": ALL,
        "enumerate(a)": 2,
        "a.values()": 1,
        "[[1]].values()": ALL,
        "{'k': []}.get('k')": ALL,
        "{'k': []}.get('k', a)": 0,
        "a.get('k')": 0,
        "Known(a)": 1,
        "known(a)": 1,
        "other(a)": 0,
        "a.other()": 0,
        "a()()": 0,
    }
    of = "class Known: pass\nclass known: pass\ndef other(a): return a\ndef it(a): pass"
    read = reading(of)
    for text, levels in calls.items():
        call = expression(text)
        assert isinstance(call, ast.Call)
        for deep in range(4):
            assert read._is_new_call(call, deep, frozenset()) == (deep < levels), text


def test_an_annotation_says_what_cannot_be_changed():
    kinds = {"int": True, "str": True, "None": True, "list": False, "Thing": False}
    assert not _cannot_change(None)
    for one, two in product(kinds, repeat=2):
        for text in (f"{one} | {two}", f"tuple[{one}, {two}]", f"'{one}'"):
            fixed = kinds[one] and (kinds[two] or text.startswith("'"))
            assert _cannot_change(expression(text)) == fixed


CHANGES = {
    "a.append(1)": ["a"],
    "a.b.c = 1": ["a.b.c"],
    "del a[0]": ["a"],
    "a += [1]": ["a"],
    "n += 1": [],
    "x = []; x.append(a)": [],
    "x = a; x += [1]": ["x", "x"],
    "x = a.b; x.sort()": ["x"],
    "for y in a: y.z = 1": ["y.z"],
    "x = [a]; x[0].z = 1": ["x[0].z"],
    "return a": [],
}


def test_changes_are_told_of_what_was_not_made_in_the_function():
    for change, told in CHANGES.items():
        read = reading(f"def it(a, n: int):\n {change}")
        assert sorted(set(read._changes())) == sorted(
            {f"may change {each}" for each in told}
        ), change
    for name, told in {"__init__": [], "go": ["may change self.a"]}.items():
        read = reading(f"class C:\n def {name}(self, a): self.a = a", f"C.{name}")
        assert list(read._changes()) == told


USING = """
import os, logging, json
from os import path as p
from store import put
LOG = logging.getLogger("a")
FILE = open("a")
TABLE = json.loads("{}")
SEEN = []
def other(): SEEN.append(1)
def it(a): USE
"""
STORE = source("store.py", "def put(a): print(a)")


def read_using(text: str) -> _Reading:
    return reading(USING.replace("USE", text), "it", STORE)


def loaded(read: _Reading) -> list[ast.Name]:
    return [
        each
        for each in read.nodes
        if isinstance(each, ast.Name) and isinstance(each.ctx, ast.Load)
    ]


@pytest.mark.parametrize(
    ("text", "does"),
    [
        ("os.path.exists(a)", ["calls os.path.exists"]),
        ("os.path.join(a)", []),
        ("p.exists(a)", ["calls os.path.exists"]),
        ("os.remove", ["uses os.remove"]),
        ("put(a)", [("store", "put")]),
        ("other", [("shop", "other")]),
        ("SEEN", ["reads SEEN, which can change"]),
        ("LOG", ["uses LOG, which is made with logging.getLogger"]),
        ("FILE", ["uses FILE, an open file"]),
        ("TABLE", []),
        ("print", ["calls print"]),
        ("len, ValueError, __name__, elsewhere", []),
        ("print = 1; print", []),
    ],
)
def test_using_a_name_does_what_it_stands_for(text: str, does: list[object]):
    read = read_using(text)
    assert [each for name in loaded(read) for each in read._uses(name)] == does


def test_a_variable_does_what_it_was_made_with():
    read = read_using("pass")
    made = {
        "1": [],
        "open('a')": ["uses V, an open file"],
        "logging.getLogger()": ["uses V, which is made with logging.getLogger"],
        "json.loads('1')": [],
        "put(1)": [],
        "elsewhere()": [],
        "logging": [],
    }
    for one, two in product(made, repeat=2):
        told = list(read._made_with("V", expression(f"[{one}, {two}]")))
        assert told == made[one] + made[two]


def test_what_is_a_local_or_an_argument_is_the_functions_own():
    read = read_using("x = 1")
    for name, own in {"a": True, "x": True, "os": False, "it": False}.items():
        assert read._is_own(name) == own
    assert not read._is_own(None)


def test_the_settings_say_so_of_a_name_however_it_is_imported():
    said = ["yarl", "lib.store.put", "shop.own", "store.kept"]
    text = """
        import yarl, httpx
        from yarl import URL
        from store import put, kept, total
        def own(): pass
        def it(): pass
    """
    of = code(text, source("lib/store.py", "def put(): pass"), pure=tuple(said))
    read = _reading(of, of.definitions["shop", "it"])
    for name, rest, pure in [
        ("yarl", ["URL"], True),
        ("URL", [], True),
        ("put", [], True),
        ("kept", [], True),
        ("own", [], True),
        ("httpx", ["get"], False),
        ("total", [], False),
        ("it", [], False),
    ]:
        assert read._is_said_pure(name, rest) == pure


KEPT = """
class Base:
    def shared(self): return 1
    @property
    def size(self): return 1
class Kept(Base):
    def __init__(self): self.items = []; self.fixed = 1; self.USE
    def add(self, a): self.items.append(a)
    def it(self, a): USE
"""


def test_reading_an_attribute_tells_of_state_and_of_properties():
    for text, does in {
        "self.items": ["reads self.items, which can change"],
        "self.fixed": [],
        "self.add": [("shop", "Kept.add")],
        "self.shared": [("shop", "Base.shared")],
        "a.size": [("shop", "Base.size")],
        "a.items": [],
        "a.add": [],
    }.items():
        read = reading(KEPT.replace("self.USE", "").replace("USE", text), "Kept.it")
        node = expression(text)
        assert isinstance(node, ast.Attribute)
        assert list(read._reads(node)) == does
    # While it is made, nobody else can have changed it.
    making = reading(KEPT.replace("USE", "items"), "Kept.__init__")
    node = expression("self.items")
    assert isinstance(node, ast.Attribute)
    assert list(making._reads(node)) == []


def told(text: str, before: str = "pass") -> list[object]:
    """What the last call in a method says of itself."""
    read = reading(
        KEPT.replace("self.USE", "").replace("USE", f"{before}; {text}"), "Kept.it"
    )
    node = expression(text)
    assert isinstance(node, ast.Call)
    direct: list[object] = list(read._calls(node))
    if isinstance(node.func, ast.Name):
        assert list(read._calls_name(node.func.id, node)) == direct
    if isinstance(node.func, ast.Attribute):
        assert list(read._calls_method(node.func)) == direct
    return direct


@pytest.mark.parametrize(
    ("text", "before", "does"),
    [
        ("a()", "pass", ["calls a, which it is given"]),
        ("f()", "f = a", ["calls f, a value"]),
        ("f()", "f = lambda: 1", []),
        ("next(a)", "pass", ["takes from a"]),
        ("next(iter([1]))", "pass", []),
        ("next(x for x in a)", "pass", []),
        ("next(a.items())", "pass", []),
        ("print(a)", "pass", []),
        ("a[0]()", "pass", ["calls a[0], a value"]),
        ("(lambda: 1)()", "pass", []),
        ("self.add(a)", "pass", [("shop", "Kept.add")]),
        ("self.launch()", "pass", ["calls self.launch, which nothing is known of"]),
        ("self.count()", "pass", []),
        ("super().shared()", "pass", [("shop", "Base.shared")]),
        ("super().other()", "pass", ["calls super().other"]),
        ("super().__init__()", "pass", []),
        ("a.append(1)", "pass", []),
        ("a.count(1)", "pass", []),
        ("a.shared()", "pass", [("shop", "Base.shared")]),
        ("a.launch()", "pass", ["calls a.launch, which nothing is known of"]),
    ],
)
def test_a_call_does_what_it_calls(text: str, before: str, does: list[object]):
    assert told(text, before) == does


def test_a_function_does_all_that_its_parts_do():
    parts: dict[str, list[object]] = {
        "print(a)": ["calls print"],
        "a.append(1)": ["may change a"],
        "a()": ["calls a, which it is given"],
        "other()": [("shop", "other")],
        "global G": ["sets a global"],
        "len(a)": [],
        "with a: pass": ["enters a"],
    }
    for one, two in product(parts, repeat=2):
        for decorator, more in {
            "": [],
            "@functools.lru_cache(1)": [],
            "@noisy": ["is decorated with noisy"],
        }.items():
            for kind in ("def", "async def"):
                text = f"import functools\ndef other(): pass\n{decorator}\n{kind} it(a):\n {one}\n {two}"
                does = list(reading(text).does())
                waits = ["is async"] if kind == "async def" else []
                assert set(does) == {*parts[one], *parts[two], *more, *waits}


# From one function to those that call it.


def test_making_an_object_does_what_its_class_and_those_it_is_from_do():
    of = code(
        """
        from enum import Enum
        from httpx import Client
        class Plain: pass
        class Made:
            def __init__(self): print()
            def go(self): return 1
        class Below(Made, Plain): pass
        class Mine(Client): pass
        class Kind(Enum): A = 1
        class Said(Client): pass
        class Wrong(ValueError): pass
        def it(): print()
        """,
        pure=("shop.Said",),
    )
    for name, does in {
        "Plain": [],
        "Made": [("shop", "Made.__init__")],
        "Below": [("shop", "Made"), ("shop", "Plain")],
        "Mine": ["uses httpx.Client"],
        "Kind": [],
        "Said": [],
        "Wrong": [],
        "it": ["calls print"],
    }.items():
        assert list(_does(of, ("shop", name))) == does, name


def test_an_effect_spreads_to_everyone_that_calls():
    keys = [("shop", name) for name in "abc"]
    pairs = list(product(keys, repeat=2))
    for size in range(4):
        for calls in combinations(pairs, size):
            for own in keys:
                does = {
                    key: [called for caller, called in calls if caller == key]
                    + (["prints", "waits"] if key == own else [])
                    for key in keys
                }
                effects = _spread(does)

                reaching = {own}
                for _ in keys:
                    reaching |= {one for one, called in calls if called in reaching}
                assert set(effects) == reaching
                assert effects[own] == "prints"
                for key in reaching - {own}:
                    # It names one it calls, and says what that one does.
                    assert effects[key] in {
                        f"calls {called[1]}, which {effects[called]}"
                        for caller, called in calls
                        if caller == key and called in effects
                    }
    assert _spread({keys[0]: [("elsewhere", "x")]}) == {}


def test_functions_are_told_by_file_and_by_line():
    files = [
        source("b.py", "import a\ndef one(): a.two()\nclass C:\n def three(self): 1+1"),
        source("a.py", "def two(): print()\ndef stub(): ...\ndef four(): return 1"),
    ]
    for order in permutations(files):
        assert [
            (each.path.name, each.line, each.name) for each in functions(order)
        ] == [
            ("a.py", 1, "two"),
            ("a.py", 3, "four"),
            ("b.py", 2, "one"),
            ("b.py", 4, "C.three"),
        ]
        effects = {each.name: each.effect for each in functions(order)}
        assert effects == {
            "two": "calls print",
            "four": None,
            "one": "calls two, which calls print",
            "C.three": None,
        }
        assert all(each.effect is None for each in functions(order, ["a.two"])[1:])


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


def effects(text: str) -> dict[str, str | None]:
    found = functions([source("code.py", text)])
    return {each.name.rpartition(".")[2]: each.effect for each in found}


def test_what_does_more_than_build_its_result_is_told_from_what_does_not():
    found = effects(SETTING + DOING_MORE + BUILDING)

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
def test_the_effect_is_said(body: str, effect: str | None):
    assert effects(body).get("it") == effect


def test_what_another_file_does_is_followed_however_it_is_imported():
    texts = {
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
    }

    found = functions(
        source(f"src/shop/{name}", text, packages=1 + name.startswith("deep/"))
        for name, text in texts.items()
    )

    there = {each.name: each.effect for each in found if each.path.name == "uses.py"}
    assert [name for name, effect in there.items() if effect is None] == ["p"]
    assert len(there) == 9


def test_what_is_said_to_be_pure_is_taken_to_be():
    shop = source(
        "shop.py",
        """
        import yarl, httpx
        def join(a): return yarl.URL(a)
        def get(a): return httpx.get(a)
        def each(f): return f()
        def all(f): return each(f)
        """,
    )

    found = functions([shop], pure=["yarl", "shop.each"])

    assert [each.name for each in found if each.effect is not None] == ["get"]


def test_those_that_no_test_ran_are_listed():
    root = Path("/root")
    found = [
        Function(root / "a.py", 1, "one", "prints"),
        Function(root / "a.py", 5, "two", None),
        Function(root / "b" / "c.py", 2, "one", "waits"),
    ]
    lines = ["a.py:1 one: prints", "b/c.py:2 one: waits"]
    ran = [("/root/a.py", "one"), ("/root/b/c.py", "one"), ("/root/a.py", "two")]
    for size in range(len(ran) + 1):
        for tested in combinations(ran, size):
            left = [
                line for line, one in zip(lines, ran, strict=False) if one not in tested
            ]
            assert without_a_test(found, tested, root) == [
                *left,
                (
                    f"{len(left)} of the 2 functions that do more than build what they"
                    " return are the target of no test."
                ),
            ]
