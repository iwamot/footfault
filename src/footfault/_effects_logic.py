"""Which functions do more than build what they give from what they are given.

It is told from the text of the code, and nothing is run. A function is taken to do
no more only when everything in it is shown to be so: what nothing is known of, such
as a method of an object from elsewhere, counts as doing more.
"""

from __future__ import annotations

import ast
import builtins
import collections
import datetime as dt
import re
import sys
from collections import deque
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath

# Modules of which every function only builds what it gives, but for those below.
_PURE = frozenset(
    [
        "__future__",
        "abc",
        "ast",
        "base64",
        "binascii",
        "bisect",
        "collections",
        "collections.abc",
        "copy",
        "dataclasses",
        "datetime",
        "decimal",
        "difflib",
        "enum",
        "fnmatch",
        "fractions",
        "functools",
        "hashlib",
        "html",
        "itertools",
        "json",
        "math",
        "mimetypes",
        "numbers",
        "operator",
        "os.path",
        "packaging",
        "posixpath",
        "re",
        "statistics",
        "string",
        "textwrap",
        "tomllib",
        "types",
        "typing",
        "unicodedata",
        "urllib.parse",
        "uuid",
        "zoneinfo",
    ]
)
_NOT_PURE = frozenset(
    [
        "datetime.date.today",
        "datetime.datetime.now",
        "datetime.datetime.today",
        "datetime.datetime.utcnow",
        "json.dump",
        "json.load",
        "mimetypes.init",
        "os.path.abspath",
        "os.path.exists",
        "os.path.expanduser",
        "os.path.getatime",
        "os.path.getctime",
        "os.path.getmtime",
        "os.path.getsize",
        "os.path.isdir",
        "os.path.isfile",
        "os.path.islink",
        "os.path.ismount",
        "os.path.lexists",
        "os.path.realpath",
        "os.path.samefile",
        "tomllib.load",
        "uuid.getnode",
        "uuid.uuid1",
        "uuid.uuid4",
    ]
)
_BUILTINS = frozenset(
    [
        "abs",
        "all",
        "any",
        "ascii",
        "bin",
        "callable",
        "chr",
        "classmethod",
        "divmod",
        "enumerate",
        "filter",
        "format",
        "getattr",
        "hasattr",
        "hash",
        "hex",
        "id",
        "isinstance",
        "issubclass",
        "iter",
        "len",
        "map",
        "max",
        "min",
        "next",
        "oct",
        "ord",
        "pow",
        "property",
        "range",
        "repr",
        "reversed",
        "round",
        "slice",
        "sorted",
        "staticmethod",
        "sum",
        "super",
        "zip",
        "Ellipsis",
        "NotImplemented",
        "bool",
        "bytearray",
        "bytes",
        "complex",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "object",
        "set",
        "str",
        "tuple",
        "type",
    ]
) | {
    name
    for name, held in vars(builtins).items()
    if isinstance(held, type) and issubclass(held, BaseException)
}
# What changes the object it is called on.
_CHANGING = frozenset(
    [
        "add",
        "append",
        "appendleft",
        "clear",
        "difference_update",
        "discard",
        "extend",
        "extendleft",
        "insert",
        "intersection_update",
        "move_to_end",
        "pop",
        "popitem",
        "popleft",
        "remove",
        "reverse",
        "rotate",
        "setdefault",
        "sort",
        "symmetric_difference_update",
        "update",
        "write",
    ]
)
# What only reads it, by the names the types of Python give those.
_READING = (
    frozenset(
        name
        for kind in (
            str,
            bytes,
            dict,
            list,
            set,
            tuple,
            int,
            float,
            re.Pattern,
            re.Match,
            dt.datetime,
            dt.timedelta,
            collections.Counter,
            PurePath,
        )
        for name in dir(kind)
        if not name.startswith("_")
    )
    | {"digest", "hexdigest"}
) - (_CHANGING | {"now", "today", "utcnow"})
_DECORATORS = frozenset(
    [
        "abstractmethod",
        "cache",
        "cached_property",
        "classmethod",
        "dataclass",
        "final",
        "getter",
        "lru_cache",
        "overload",
        "override",
        "property",
        "runtime_checkable",
        "setter",
        "staticmethod",
        "total_ordering",
        "wraps",
    ]
)
_UNCHANGEABLE = frozenset(
    ["None", "bool", "bytes", "float", "frozenset", "int", "str", "tuple"]
)
# Those that give an object of their own, all of it.
_NEW = frozenset(
    [
        "bool",
        "bytes",
        "find",
        "findall",
        "finditer",
        "float",
        "format",
        "fullmatch",
        "group",
        "groups",
        "int",
        "join",
        "len",
        "loads",
        "deepcopy",
        "lower",
        "match",
        "object",
        "parse",
        "partition",
        "range",
        "replace",
        "rsplit",
        "search",
        "split",
        "splitlines",
        "str",
        "strip",
        "upper",
    ]
)
# Those that give one of their own, holding what they are given.
_NEW_AROUND = frozenset(
    [
        "Counter",
        "OrderedDict",
        "copy",
        "deque",
        "dict",
        "filter",
        "frozenset",
        "list",
        "reversed",
        "set",
        "sorted",
        "tuple",
    ]
)

# How many levels of what an object holds are looked into.
_DEEPEST = 8

_Def = ast.FunctionDef | ast.AsyncFunctionDef
# The modules of Python, and everything it has without an import.
_STANDARD = sys.stdlib_module_names
_BUILTIN = frozenset(dir(builtins))

# A function or a class: the module, and the name in it, as `Store.save`.
_Key = tuple[str, str]
# What a function does: in words, where it is an effect, or whom it calls.
_Does = str | _Key


@dataclass(frozen=True)
class Function:
    """A function of the code, and what it does besides building what it gives."""

    path: Path
    line: int
    name: str
    effect: str | None


@dataclass(frozen=True)
class Source:
    """A file as it was read."""

    path: Path
    # Where it is below the root, as `("shop", "reply")` for `shop/reply.py`, and
    # `("shop",)` for `shop/__init__.py`.
    parts: tuple[str, ...]
    # Of the folder each part is in, whether it is a package itself.
    packages: tuple[bool, ...]
    text: str

    @property
    def name(self) -> str:
        return ".".join(self.parts)


@dataclass(frozen=True)
class _Module:
    """A file, and what is held under the names in it."""

    name: str
    path: Path
    tree: ast.Module
    # The module each imported name is from, and its name there.
    imported: Mapping[str, tuple[str, str | None]]
    held: Mapping[str, ast.expr]
    # The module each name imports, which is the same for all the files.
    known_as: Mapping[str, str]


@dataclass(frozen=True)
class _Definition:
    module: _Module
    node: _Def | ast.ClassDef
    # The class a method is of.
    owner: str | None = None


_Definitions = Mapping[_Key, _Definition]


def functions(sources: Iterable[Source], pure: Collection[str] = ()) -> list[Function]:
    """
    Find every function of the files, with what it does besides building what it gives.

    Args:
        sources (Iterable[Source]): The files.
        pure (Collection[str]): Modules and functions said to do nothing else, as
            `yarl` or `shop.price.total`.

    Returns:
        list[Function]: The functions, by file and by line. Those within a function
            are part of it, and those with no body, as of a protocol, are left out.
    """
    code = _code(sources, frozenset(pure))
    effects = _spread({key: list(_does(code, key)) for key in code.definitions})
    found = [
        Function(
            definition.module.path, definition.node.lineno, key[1], effects.get(key)
        )
        for key, definition in code.definitions.items()
        if isinstance(definition.node, _Def) and not _is_stub(definition.node)
    ]
    return sorted(found, key=lambda function: (function.path, function.line))


def _nodes(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes in `node`, itself first, but for annotations, which do nothing."""
    waiting = deque([node])
    while waiting:
        each = waiting.popleft()
        yield each
        for name, value in ast.iter_fields(each):
            if name in ("annotation", "returns", "type_params"):
                continue
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    waiting.append(child)


def _dotted(node: ast.expr) -> tuple[str, list[str]] | None:
    """`a.b.c` as `a` and the names after it."""
    rest: list[str] = []
    while isinstance(node, ast.Attribute):
        rest.insert(0, node.attr)
        node = node.value
    return (node.id, rest) if isinstance(node, ast.Name) else None


def _base(node: ast.AST) -> str | None:
    """The name an expression starts from: `a` in `a.b[0].c()`."""
    while isinstance(node, ast.Attribute | ast.Subscript | ast.Call):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _changed(nodes: Sequence[ast.AST]) -> Iterator[ast.expr]:
    """Every object that is changed in place, as it is written."""
    for node in nodes:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign | ast.Delete):
            targets = node.targets
        elif (
            isinstance(node, ast.AugAssign | ast.For | ast.AsyncFor)
            or isinstance(node, ast.AnnAssign)
            and node.value is not None
            or isinstance(node, ast.comprehension)
        ):
            targets = [node.target]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CHANGING
        ):
            yield node.func.value
        for target in targets:
            for each in ast.walk(target):
                if isinstance(each, ast.Attribute | ast.Subscript) and isinstance(
                    each.ctx, ast.Store | ast.Del
                ):
                    yield each.value


def _attribute_of_self(node: ast.expr) -> str | None:
    """`items` in `self.items[0].name`."""
    last = None
    at: ast.expr = node
    while isinstance(at, ast.Attribute | ast.Subscript | ast.Call):
        if isinstance(at, ast.Attribute):
            last = at.attr
        at = at.func if isinstance(at, ast.Call) else at.value
    return last if isinstance(at, ast.Name) and at.id == "self" else None


def _is_stub(node: _Def) -> bool:
    return all(
        isinstance(each, ast.Pass)
        or (isinstance(each, ast.Expr) and isinstance(each.value, ast.Constant))
        for each in node.body
    )


def _arguments(nodes: Iterable[ast.AST]) -> dict[str, ast.expr | None]:
    """The arguments, those of functions within too, with their annotations."""
    return {node.arg: node.annotation for node in nodes if isinstance(node, ast.arg)}


def _locals(node: _Def, nodes: Iterable[ast.AST]) -> set[str]:
    found: set[str] = set()
    for each in nodes:
        name: str | None = None
        if isinstance(each, ast.Name) and isinstance(each.ctx, ast.Store):
            name = each.id
        elif (
            each is not node
            and isinstance(each, _Def | ast.ClassDef)
            or isinstance(each, ast.ExceptHandler | ast.MatchAs | ast.MatchStar)
        ):
            name = each.name
        elif isinstance(each, ast.MatchMapping):
            name = each.rest
        if name is not None:
            found.add(name)
    return found


def _importable(parts: Sequence[str], packages: Sequence[bool]) -> list[str]:
    """What a file can be imported as: from the root, and from each folder on the way.
    A folder that is itself a package is not one to import from."""
    return [
        ".".join(parts[at:])
        for at, (part, package) in enumerate(zip(parts, packages, strict=True))
        if not package and part not in _STANDARD
    ]


def _known_as(sources: Iterable[Source]) -> dict[str, str]:
    """The module each name imports. Of two files with one name, it is the first."""
    known: dict[str, str] = {}
    for source in sources:
        for name in _importable(source.parts, source.packages):
            known.setdefault(name, source.name)
    return known


def _imported(
    tree: ast.Module, package: Sequence[str], known_as: Mapping[str, str]
) -> dict[str, tuple[str, str | None]]:
    """The module each name imported in a file is from, and its name there. The file
    is in `package`, which is what a relative import starts from."""
    found: dict[str, tuple[str, str | None]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                found[alias.asname or top] = (alias.name if alias.asname else top, None)
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                above = package[: len(package) - node.level + 1]
                source = ".".join([*above, *([source] if source else [])])
            source = known_as.get(source, source)
            for alias in node.names:
                found[alias.asname or alias.name] = (source, alias.name)
    return found


def _held(tree: ast.Module) -> dict[str, ast.expr]:
    """What each variable of a module was given, the last time."""
    found: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value
    return found


def _module(source: Source, known_as: Mapping[str, str]) -> _Module:
    tree = ast.parse(source.text, str(source.path))
    parts = source.parts
    package = parts if source.path.name == "__init__.py" else parts[:-1]
    return _Module(
        source.name,
        source.path,
        tree,
        _imported(tree, package, known_as),
        _held(tree),
        known_as,
    )


def _defined(module: _Module) -> Iterator[tuple[_Key, _Definition]]:
    """The functions, the classes and the methods of a module, as they are written: a
    property that can be set is there twice."""
    for node in module.tree.body:
        if isinstance(node, _Def | ast.ClassDef):
            yield (module.name, node.name), _Definition(module, node)
        if isinstance(node, ast.ClassDef):
            for each in node.body:
                if isinstance(each, _Def):
                    key = (module.name, f"{node.name}.{each.name}")
                    yield key, _Definition(module, each, node.name)


def _is_property(node: _Def) -> bool:
    named = [_dotted(each) for each in node.decorator_list]
    given = {[first, *rest][-1] for first, rest in filter(None, named)}
    return not given.isdisjoint(["property", "cached_property"])


def _by_name(
    defined: Iterable[tuple[_Key, _Definition]], *, properties: bool
) -> dict[str, list[_Key]]:
    """The methods that have a body, or else the properties, under their own names."""
    found: dict[str, list[_Key]] = {}
    for key, definition in defined:
        node = definition.node
        if (
            definition.owner is not None
            and isinstance(node, _Def)
            and not _is_stub(node)
            and _is_property(node) == properties
        ):
            found.setdefault(node.name, []).append(key)
    return found


def _changed_variables(module: _Module) -> Iterator[_Key]:
    """The variables of modules that some function of this one changes."""
    for node in ast.walk(module.tree):
        if not isinstance(node, _Def):
            continue
        nodes = list(_nodes(node))
        own = _arguments(nodes).keys() | _locals(node, nodes)
        for each in nodes:
            if isinstance(each, ast.Global):
                yield from ((module.name, name) for name in each.names)
        for changed in _changed(nodes):
            name = _base(changed)
            if name is None or name in own:
                continue
            source, there = module.imported.get(name, (module.name, name))
            if there is not None:
                yield source, there


def _bases(definitions: _Definitions, owner: _Key) -> Iterator[_Key]:
    """The classes a class is made from, those of other libraries too."""
    definition = definitions[owner]
    if isinstance(definition.node, ast.ClassDef):
        for base in definition.node.bases:
            # `C` of `C[int]`, or what is called to make the class.
            while isinstance(base, ast.Subscript | ast.Call):
                base = base.value if isinstance(base, ast.Subscript) else base.func
            named = _dotted(base)
            if named is None:
                continue
            name, rest = named
            source, there = definition.module.imported.get(name, (owner[0], name))
            if (
                name in definition.module.imported
                and rest
                and ((source, there) not in definitions)
            ):
                # `Client` of the module `httpx`, or of one within it.
                inner = [source, *([there] if there else []), *rest[:-1]]
                module = ".".join(inner)
                yield definition.module.known_as.get(module, module), rest[-1]
            else:
                yield source, there or name


def _with_bases(definitions: _Definitions, owner: _Key) -> Iterator[_Key]:
    """A class and those here that it is made from, the nearest first."""
    waiting, seen = deque([owner]), {owner}
    while waiting:
        each = waiting.popleft()
        if each not in definitions:
            continue
        yield each
        for base in _bases(definitions, each):
            if base not in seen:
                seen.add(base)
                waiting.append(base)


def _member(definitions: _Definitions, owner: _Key, name: str) -> _Key | None:
    """The method or the property a class has, or gets from another here."""
    for each in _with_bases(definitions, owner):
        key = (each[0], f"{each[1]}.{name}")
        if key in definitions:
            return key
    return None


def _state(definitions: _Definitions, owner: _Key) -> frozenset[str]:
    """The attributes that methods change once the object is made."""
    found: set[str] = set()
    for each_owner in _with_bases(definitions, owner):
        for each in definitions[each_owner].node.body:
            if not isinstance(each, _Def) or each.name in _MAKING:
                continue
            nodes = list(_nodes(each))
            for one in nodes:
                if (
                    isinstance(one, ast.Attribute)
                    and isinstance(one.ctx, ast.Store | ast.Del)
                    and _base(one.value) == "self"
                ):
                    found.add(_attribute_of_self(one) or one.attr)
            changed = (_attribute_of_self(one) for one in _changed(nodes))
            found.update(name for name in changed if name is not None)
    return frozenset(found)


def _code(sources: Iterable[Source], pure: Collection[str]) -> _Code:
    sources = sorted(sources, key=lambda source: source.path)
    known_as = _known_as(sources)
    # Of two files with one name, it is the last.
    modules = {source.name: _module(source, known_as) for source in sources}
    defined = [each for module in modules.values() for each in _defined(module)]
    definitions = dict(defined)
    owners = {
        (key[0], definition.owner)
        for key, definition in defined
        if definition.owner is not None
    }
    return _Code(
        pure=pure,
        modules=modules,
        known_as=known_as,
        definitions=definitions,
        properties=_by_name(defined, properties=True),
        methods=_by_name(defined, properties=False),
        states={owner: _state(definitions, owner) for owner in owners},
        shared=frozenset(
            changed
            for module in modules.values()
            for changed in _changed_variables(module)
        ),
    )


@dataclass(frozen=True)
class _Code:
    """The files, and what is defined in them."""

    pure: Collection[str]
    modules: Mapping[str, _Module]
    # The module each name imports.
    known_as: Mapping[str, str]
    definitions: _Definitions
    properties: Mapping[str, Sequence[_Key]]
    methods: Mapping[str, Sequence[_Key]]
    # The attributes of each class that its methods change.
    states: Mapping[_Key, Collection[str]]
    # The variables of modules that some function changes.
    shared: Collection[_Key]

    def is_said_pure(self, name: str) -> bool:
        parts = name.split(".")
        return any(
            ".".join(parts[:end]) in self.pure for end in range(1, len(parts) + 1)
        )

    def names_of(self, key: _Key) -> Iterator[str]:
        for known, module in self.known_as.items():
            if module == key[0]:
                yield f"{known}.{key[1]}"

    def reach(self, source: str, rest: Sequence[str]) -> _Does | None:
        """What using `source.rest` does, or nothing."""
        path = ".".join([source, *rest])
        if self.is_said_pure(path):
            return None
        for end in range(len(rest), -1, -1):
            if ".".join([source, *rest[:end]]) in _NOT_PURE:
                return f"calls {path}"
        for end in range(len(rest), -1, -1):
            name = ".".join([source, *rest[:end]])
            if name in _PURE or name.partition(".")[0] == "packaging":
                return None
            module = self.modules.get(self.known_as.get(name, name))
            if module is None:
                continue
            if end == len(rest):
                return None
            held, after = rest[end], rest[end + 1 :]
            if (module.name, held) in self.definitions:
                return module.name, held
            if (module.name, held) in self.shared:
                return f"reads {held}, which can change"
            if held in module.imported:
                further, there = module.imported[held]
                return self.reach(further, [*([there] if there else []), *after])
            return None
        return f"uses {path}"


def _does(code: _Code, key: _Key) -> Iterator[_Does]:
    """What a function or making an object of a class does. A function that is said to
    do nothing else is not looked into."""
    if any(map(code.is_said_pure, code.names_of(key))):
        return
    definition = code.definitions[key]
    if isinstance(definition.node, _Def):
        yield from _reading(code, definition).does()
        return
    for name in _MAKING:
        made = (key[0], f"{key[1]}.{name}")
        if made in code.definitions:
            yield made
    for base in _bases(code.definitions, key):
        if base in code.definitions:
            yield base
        elif base[1] not in _BUILTINS and (does := code.reach(base[0], [base[1]])):
            yield does


def _spread(does: Mapping[_Key, Sequence[_Does]]) -> dict[_Key, str]:
    """The effect of each function that has one, in words: the first of its own, or
    that of one it calls."""
    effects: dict[_Key, str] = {}
    callers: dict[_Key, list[_Key]] = {}
    for key, each in does.items():
        own = next((one for one in each if isinstance(one, str)), None)
        if own is not None:
            effects[key] = own
            continue
        for called in each:
            if not isinstance(called, str):
                callers.setdefault(called, []).append(key)
    waiting = deque(effects)
    while waiting:
        called = waiting.popleft()
        for caller in callers.get(called, []):
            if caller not in effects:
                effects[caller] = f"calls {called[1]}, which {effects[called]}"
                waiting.append(caller)
    return effects


_MAKING = ("__new__", "__init__", "__post_init__")


def _bound(target: ast.expr, value: ast.expr) -> Iterator[tuple[str, ast.expr]]:
    """The names that a value is given to, each with its part of it: an item of
    something is a `Starred` of it."""
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, ast.Tuple | ast.List):
        alike = isinstance(value, ast.Tuple) and len(value.elts) == len(target.elts)
        for at, each in enumerate(target.elts):
            part = (
                value.elts[at]
                if alike and isinstance(value, ast.Tuple)
                else ast.Starred(value)
            )
            yield from _bound(
                each.value if isinstance(each, ast.Starred) else each, part
            )


def _given(nodes: Iterable[ast.AST]) -> dict[str, list[ast.expr]]:
    """What each local name was given, all the times it was."""
    found: dict[str, list[ast.expr]] = {}
    for node in nodes:
        pairs: list[tuple[ast.expr, ast.expr]] = []
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value:
            pairs = [(node.target, node.value)]
        elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            pairs = [(node.target, ast.Starred(node.iter))]
        elif isinstance(node, ast.With | ast.AsyncWith):
            pairs = [
                (item.optional_vars, item.context_expr)
                for item in node.items
                if item.optional_vars is not None
            ]
        for target, value in pairs:
            for name, part in _bound(target, value):
                found.setdefault(name, []).append(part)
    return found


def _reading(code: _Code, definition: _Definition) -> _Reading:
    node, module = definition.node, definition.module
    assert isinstance(node, _Def)
    nodes = list(_nodes(node))
    arguments, given = _arguments(nodes), _given(nodes)
    builds_self = definition.owner is not None and node.name in _MAKING
    # What is being made is new, and no argument, unless it is said to be of a type.
    making = {
        name
        for name in ("self", "cls")
        if builds_self and arguments.get(name, name) is None
    }
    return _Reading(
        code=code,
        module=module,
        node=node,
        nodes=nodes,
        owner=None if definition.owner is None else (module.name, definition.owner),
        builds_self=builds_self,
        arguments={
            name: annotation
            for name, annotation in arguments.items()
            if not (builds_self and name in ("self", "cls"))
        },
        own=_locals(node, nodes) | making,
        parents={child: each for each in nodes for child in ast.iter_child_nodes(each)},
        given=given
        | {name: [ast.Constant(None), *given.get(name, [])] for name in making},
    )


@dataclass(frozen=True)
class _Reading:
    """One function, read for what it does."""

    code: _Code
    module: _Module
    node: _Def
    nodes: Sequence[ast.AST]
    owner: _Key | None
    # Whether it is a method that makes the object.
    builds_self: bool
    arguments: Mapping[str, ast.expr | None]
    own: Collection[str]
    parents: Mapping[ast.AST, ast.AST]
    given: Mapping[str, Sequence[ast.expr]]

    def _is_new(
        self,
        node: ast.expr,
        deep: int = 0,
        seen: frozenset[tuple[str, int]] = frozenset(),
    ) -> bool:
        """Whether an object is made in the function, so that changing it changes
        nothing of others. With `deep`, what it holds, that many levels down, is too."""

        def new(each: ast.expr, down: int = deep) -> bool:
            return self._is_new(each, max(down, 0), seen)

        match node:
            case ast.Constant() | ast.JoinedStr() | ast.Compare():
                return True
            case ast.Starred(value=value):
                return new(value, deep + 1)
            case ast.BinOp(left=left, right=right):
                return not deep or (new(left) and new(right))
            case ast.IfExp(body=body, orelse=orelse):
                return new(body) and new(orelse)
            case ast.BoolOp(values=values):
                return all(map(new, values))
            case ast.List(elts=parts) | ast.Tuple(elts=parts) | ast.Set(elts=parts):
                return not deep or all(new(each, deep - 1) for each in parts)
            case ast.Dict(keys=keys, values=values):
                return not deep or all(
                    new(value, deep if key is None else deep - 1)
                    for key, value in zip(keys, values, strict=True)
                )
            case ast.ListComp() | ast.SetComp() | ast.GeneratorExp():
                return not deep or new(node.elt, deep - 1)
            case ast.DictComp(value=value):
                return not deep or new(value, deep - 1)
            case ast.Name(id=name):
                return self._is_new_name(name, deep, seen)
            case ast.Subscript(value=value, slice=part):
                return new(value, deep if isinstance(part, ast.Slice) else deep + 1)
            case ast.Attribute(value=value):
                return new(value, deep + 1)
            case ast.Call():
                return self._is_new_call(node, deep, seen)
        return False

    def _is_new_name(
        self, name: str, deep: int, seen: frozenset[tuple[str, int]]
    ) -> bool:
        # A name that is given an item of itself, as `node = node.next` does, asks for
        # one level more each time around.
        deep = min(deep, _DEEPEST)
        if (name, deep) in seen:
            return True
        if name in self.arguments or name not in self.given:
            return False
        seen |= {(name, deep)}
        return all(self._is_new(each, deep, seen) for each in self.given[name]) and (
            not deep
            or all(self._is_new(each, deep - 1, seen) for each in self._put_in(name))
        )

    def _is_new_call(
        self, node: ast.Call, deep: int, seen: frozenset[tuple[str, int]]
    ) -> bool:
        def new(each: ast.expr, down: int) -> bool:
            return self._is_new(each, max(down, 0), seen)

        method = node.func if isinstance(node.func, ast.Attribute) else None
        name = method.attr if method else _base(node.func) or ""
        given = [*node.args, *(each.value for each in node.keywords)]
        if name in _NEW or name == "defaultdict":
            return True
        if name in _NEW_AROUND:
            return not deep or (
                all(new(each, deep) for each in given)
                and (name != "copy" or method is None or new(method.value, deep))
            )
        if name in ("enumerate", "zip"):
            return deep < 2 or all(new(each, deep - 1) for each in given)
        if method is not None and name in ("items", "keys", "values"):
            pair = name == "items"
            return deep < 1 + pair or new(method.value, deep - pair)
        if method is not None and name in ("get", "pop", "setdefault"):
            return new(method.value, deep + 1) and all(
                new(each, deep) for each in given[1:]
            )
        source, there = self.module.imported.get(name, (self.module.name, name))
        made = self.code.definitions.get((source, there or name))
        if name[:1].isupper() or (made and isinstance(made.node, ast.ClassDef)):
            return not deep or all(new(each, deep - 1) for each in given)
        return False

    def _put_in(self, name: str) -> Iterator[ast.expr]:
        """What is put into what a local name holds."""

        def is_it(node: ast.AST) -> bool:
            return isinstance(node, ast.Name) and node.id == name

        for node in self.nodes:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Subscript | ast.Attribute) and is_it(
                        target.value
                    ):
                        yield node.value
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and is_it(node.func.value)
            ):
                if node.func.attr in ("add", "append", "appendleft"):
                    yield from node.args
                elif node.func.attr in ("insert", "setdefault"):
                    yield from node.args[1:]
                elif node.func.attr in ("extend", "update"):
                    yield from map(ast.Starred, node.args)

    def does(self) -> Iterator[_Does]:
        """What the function does besides building what it gives."""
        if isinstance(self.node, ast.AsyncFunctionDef) or any(
            isinstance(node, ast.Await | ast.AsyncFor | ast.AsyncWith)
            for node in self.nodes
        ):
            yield "is async"
        if any(isinstance(node, ast.Global) for node in self.nodes):
            yield "sets a global"
        for decorator in self.node.decorator_list:
            called = decorator.func if isinstance(decorator, ast.Call) else decorator
            named = _dotted(called)
            name = ".".join([named[0], *named[1]]) if named else ast.unparse(called)
            if name.rpartition(".")[2] not in _DECORATORS and not (
                named and self._is_said_pure(*named)
            ):
                yield f"is decorated with {name}"
        yield from self._changes()
        for node in self.nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                yield from self._uses(node)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                yield from self._reads(node)
            elif isinstance(node, ast.With):
                for item in node.items:
                    if self._is_own(_base(item.context_expr)):
                        yield f"enters {ast.unparse(item.context_expr)}"
            elif isinstance(node, ast.Call):
                yield from self._calls(node)

    def _is_said_pure(self, name: str, rest: Sequence[str]) -> bool:
        """Whether the settings say so of a name of the module."""
        source, there = self.module.imported.get(name, (self.module.name, name))
        path = ".".join([source, *([there] if there else []), *rest])
        if self.code.is_said_pure(path):
            return True
        key = (source, there or name)
        return any(map(self.code.is_said_pure, self.code.names_of(key)))

    def _is_own(self, name: str | None) -> bool:
        return name in self.arguments or name in self.own

    def _changes(self) -> Iterator[str]:
        for node in self.nodes:
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                name = node.target.id
                if name in self.arguments:
                    if not _cannot_change(self.arguments[name]):
                        yield f"may change {name}"
                elif isinstance(
                    node.value, ast.List | ast.ListComp | ast.Set | ast.Dict
                ) and not self._is_new(ast.Name(name)):
                    yield f"may change {name}"
        for changed in _changed(self.nodes):
            making = self.builds_self and isinstance(changed, ast.Name)
            if making and _base(changed) == "self":
                continue
            if not self._is_new(changed):
                # Of `self.at = 1`, what is written is told, and not `self` alone.
                around = self.parents.get(changed)
                written = isinstance(around, ast.Attribute) and isinstance(
                    around.ctx, ast.Store | ast.Del
                )
                told = around if written else changed
                yield f"may change {ast.unparse(told or changed)}"

    def _uses(self, node: ast.Name) -> Iterator[_Does]:
        name, module = node.id, self.module
        if self._is_own(name):
            return
        if name in module.imported:
            source, there = module.imported[name]
            rest = [] if there is None else [there]
            at: ast.AST = node
            while isinstance(above := self.parents.get(at), ast.Attribute):
                at = above
                rest.append(above.attr)
            if (does := self.code.reach(source, rest)) is not None:
                yield does
        elif (module.name, name) in self.code.definitions:
            yield module.name, name
        elif (module.name, name) in self.code.shared:
            yield f"reads {name}, which can change"
        elif name in module.held:
            yield from self._made_with(name, module.held[name])
        elif name not in _BUILTINS and name in _BUILTIN and not name.startswith("__"):
            yield f"calls {name}"

    def _made_with(self, name: str, value: ast.expr) -> Iterator[_Does]:
        """What using a variable of the module does, told by the calls it was made
        with: a logger or a client is not for building a value."""
        for node in _nodes(value):
            called = _dotted(node.func) if isinstance(node, ast.Call) else None
            if called is None:
                continue
            first, rest = called
            if first == "open":
                yield f"uses {name}, an open file"
            elif first in self.module.imported:
                source, there = self.module.imported[first]
                does = self.code.reach(source, [*([there] if there else []), *rest])
                if isinstance(does, str):
                    yield f"uses {name}, which is made with {'.'.join([first, *rest])}"

    def _reads(self, node: ast.Attribute) -> Iterator[_Does]:
        if self.owner and isinstance(node.value, ast.Name) and node.value.id == "self":
            if not self.builds_self and node.attr in self.code.states[self.owner]:
                yield f"reads self.{node.attr}, which can change"
            if (
                member := _member(self.code.definitions, self.owner, node.attr)
            ) is not None:
                yield member
        elif not (
            isinstance(node.value, ast.Name) and node.value.id in self.module.imported
        ):
            yield from self.code.properties.get(node.attr, [])

    def _calls(self, node: ast.Call) -> Iterator[_Does]:
        called = node.func
        if isinstance(called, ast.Name):
            yield from self._calls_name(called.id, node)
        elif isinstance(called, ast.Attribute):
            yield from self._calls_method(called)
        elif not isinstance(called, ast.Lambda):
            yield f"calls {ast.unparse(called)}, a value"

    def _calls_name(self, name: str, node: ast.Call) -> Iterator[_Does]:
        if name in self.arguments:
            if not (name == "cls" and self.owner):
                yield f"calls {name}, which it is given"
        elif name in self.own:
            within = any(
                isinstance(each, _Def | ast.ClassDef) and each.name == name
                for each in self.nodes
            )
            given = self.given.get(name, [])
            written = given and all(isinstance(each, ast.Lambda) for each in given)
            if not within and not written:
                yield f"calls {name}, a value"
        elif name == "next" and node.args and not self._is_new(node.args[0]):
            taken = node.args[0]
            if not isinstance(taken, ast.Call | ast.GeneratorExp) or (
                _base(taken) in self.arguments
            ):
                yield f"takes from {ast.unparse(taken)}"

    def _calls_method(self, called: ast.Attribute) -> Iterator[_Does]:
        named = _dotted(called)
        if named and named[0] in self.module.imported and not self._is_own(named[0]):
            return
        name = called.attr
        if (
            self.owner
            and isinstance(called.value, ast.Name)
            and (called.value.id in ("self", "cls"))
        ):
            member = _member(self.code.definitions, self.owner, name)
            if member is not None:
                yield member
            elif name not in _READING:
                yield f"calls {called.value.id}.{name}, which nothing is known of"
            return
        if isinstance(called.value, ast.Call) and _base(called.value) == "super":
            if self.owner and not name.startswith("__"):
                bases = _bases(self.code.definitions, self.owner)
                own = [each for each in bases if each in self.code.definitions]
                found = [_member(self.code.definitions, each, name) for each in own]
                members = [each for each in found if each is not None]
                yield from members[:1] or [f"calls super().{name}"]
            return
        if name in _CHANGING or name in _READING:
            return
        yield from self.code.methods.get(name) or [
            f"calls {ast.unparse(called)}, which nothing is known of"
        ]


def _cannot_change(annotation: ast.expr | None) -> bool:
    """Whether what is annotated so cannot be changed in place, as a number."""
    if annotation is None:
        return False
    names = {
        node.id if isinstance(node, ast.Name) else str(node.value)
        for node in ast.walk(annotation)
        if isinstance(node, ast.Name | ast.Constant)
    }
    return names <= _UNCHANGEABLE


def without_a_test(
    found: Iterable[Function], tested: Collection[tuple[str, str]], root: Path
) -> list[str]:
    """
    Tell the functions that do more than build what they give, and that no test ran.

    Args:
        found (Iterable[Function]): The functions of the code.
        tested (Collection[tuple[str, str]]): The file and the name of each function
            that a test gave to `run` as the target.
        root (Path): The folder to show the files from.

    Returns:
        list[str]: A line for each, and one with how many there are.
    """
    doing_more = [each for each in found if each.effect is not None]
    left = [each for each in doing_more if (str(each.path), each.name) not in tested]
    return [
        *(
            f"{each.path.relative_to(root).as_posix()}:{each.line} {each.name}:"
            f" {each.effect}"
            for each in left
        ),
        (
            f"{len(left)} of the {len(doing_more)} functions that do more than build"
            " what they return are the target of no test."
        ),
    ]
