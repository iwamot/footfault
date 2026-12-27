"""`python -m footfault guide` prints how to write a test with footfault."""

from __future__ import annotations

import sys
from importlib.resources import files


def main(arguments: list[str]) -> int:
    if arguments != ["guide"]:
        print(
            "footfault: `python -m footfault guide` prints how to write a test.",
            file=sys.stderr,
        )
        return 2
    print(files("footfault").joinpath("guide.md").read_text(encoding="utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
