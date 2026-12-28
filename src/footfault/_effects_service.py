"""Reading the files of the code, for `_effects_logic` to tell what each function does."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from pathlib import Path

from footfault._effects_logic import Function, Source, functions


def functions_in(
    paths: Iterable[Path], *, root: Path, pure: Collection[str] = ()
) -> list[Function]:
    """
    Read the files, and find every function with what it does besides building what
    it gives.

    Args:
        paths (Iterable[Path]): The files, below `root`.
        root (Path): The folder that imports can be named from, as can each below it.
        pure (Collection[str]): Modules and functions said to do nothing else, as
            `yarl` or `shop.price.total`.

    Returns:
        list[Function]: The functions, by file and by line.
    """
    return functions([_read(path, root) for path in paths], pure)


def _read(path: Path, root: Path) -> Source:
    parts = path.relative_to(root).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    folders = [root.joinpath(*parts[:at]) for at in range(len(parts))]
    return Source(
        path=path,
        parts=parts,
        packages=tuple((folder / "__init__.py").exists() for folder in folders),
        text=path.read_text(encoding="utf-8"),
    )


def files_in(source: Path) -> list[Path]:
    """
    Find the Python files of a folder, but for those in hidden ones, as `.venv`.

    Args:
        source (Path): The folder, or one file.

    Returns:
        list[Path]: The files.
    """
    if source.is_file():
        return [source]
    return sorted(
        path
        for path in source.rglob("*.py")
        if not any(
            part.startswith(".") or part in ("node_modules", "site-packages")
            for part in path.relative_to(source).parts
        )
    )
