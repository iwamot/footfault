"""`python -m footfault` prints how to write a test with footfault."""

from __future__ import annotations

from importlib.resources import files

print(files("footfault").joinpath("guide.md").read_text(encoding="utf-8"), end="")
