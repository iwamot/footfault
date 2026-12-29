"""A second footfault, to fail what the first one calls as it runs."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

import pytest

import footfault


@pytest.fixture(scope="session")
def another(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    """
    footfault once more, under a name of its own.

    Runs of one footfault go one at a time, and it leaves its own calls alone. Another
    has a lock of its own and takes this one for code under test, so it can drive
    `run` itself.
    """
    name = "another_footfault"
    folder = tmp_path_factory.mktemp("another")
    copy = folder / name
    copy.mkdir()
    for module in Path(footfault.__file__).parent.glob("*.py"):
        text = module.read_text(encoding="utf-8")
        renamed = text.replace("from footfault", f"from {name}")
        (copy / module.name).write_text(renamed, encoding="utf-8")
    sys.path.insert(0, str(folder))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(folder))
