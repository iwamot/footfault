"""The places that catch a failure and that no test entered."""

from __future__ import annotations

import ast
from collections.abc import Collection, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Handler:
    """One `except` of a file."""

    line: int
    # What it catches, as written, or nothing for a bare `except`.
    catches: str
    # The function it is in, with the classes and functions around that.
    inside: str
    # The first and last lines of what it does with the failure.
    first: int
    last: int


def handlers(source: str) -> list[Handler]:
    """
    Find every `except` of a file.

    Args:
        source (str): The file's text.

    Returns:
        list[Handler]: The handlers, in the order of their lines.
    """
    found: list[Handler] = []

    def walk(node: ast.AST, inside: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ExceptHandler):
                found.append(
                    Handler(
                        line=child.lineno,
                        catches="" if child.type is None else ast.unparse(child.type),
                        inside=".".join(inside),
                        first=child.body[0].lineno,
                        last=child.body[-1].end_lineno or child.body[-1].lineno,
                    )
                )
            named = isinstance(
                child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            )
            walk(child, (*inside, child.name) if named else inside)

    walk(ast.parse(source), ())
    return sorted(found, key=lambda handler: handler.line)


def unentered(source: str, executed: Collection[int]) -> list[Handler]:
    """
    Find the handlers of a file that were never entered.

    Args:
        source (str): The file's text.
        executed (Collection[int]): The lines of it that were executed.

    Returns:
        list[Handler]: Those with no line executed of what they do.
    """
    return [
        handler
        for handler in handlers(source)
        if not any(handler.first <= line <= handler.last for line in executed)
    ]


def report(files: Mapping[str, tuple[int, list[Handler]]]) -> str:
    """
    Tell the handlers no test entered, a line each, and how many of all.

    Args:
        files (Mapping[str, tuple[int, list[Handler]]]): By file, how many
            handlers it has and those never entered.

    Returns:
        str: The lines, ending with the count.
    """
    lines = [
        f"{path}:{handler.line} except"
        f"{' ' + handler.catches if handler.catches else ''}"
        f"{', in ' + handler.inside if handler.inside else ''}"
        for path, (_, missed) in sorted(files.items())
        for handler in missed
    ]
    total = sum(count for count, _ in files.values())
    lines.append(
        f"{len(lines)} of {total} places that catch a failure were entered by no test."
    )
    return "\n".join(lines)
