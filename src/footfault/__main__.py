"""`python -m footfault guide` prints how to write a test with footfault.

`python -m footfault untested` lists the places that catch a failure and
that no test entered, from the coverage data of the last run of the tests.
"""

from __future__ import annotations

import sys
from importlib.resources import files
from pathlib import Path

from footfault._untested import Handler, handlers, report, untested


def _untested(data_file: str) -> int:
    try:
        from coverage import CoverageData
    except ImportError:
        print(
            "footfault: `untested` reads coverage data, and coverage is not"
            " installed. Install coverage, or pytest-cov.",
            file=sys.stderr,
        )
        return 2
    if not Path(data_file).is_file():
        print(
            f"footfault: no coverage data at {data_file}. Run the tests under"
            " coverage first, as `pytest --cov` does, or give the data file:"
            " `python -m footfault untested PATH`.",
            file=sys.stderr,
        )
        return 2
    data = CoverageData(basename=data_file)
    data.read()
    here = Path.cwd()
    found: dict[str, tuple[int, list[Handler]]] = {}
    for measured in sorted(data.measured_files()):
        path = Path(measured)
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        shown = path.relative_to(here) if path.is_relative_to(here) else path
        found[shown.as_posix()] = (
            len(handlers(source)),
            untested(source, data.lines(measured) or []),
        )
    print(report(found))
    return 0


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["untested"] and len(arguments) <= 2:
        return _untested(arguments[1] if len(arguments) == 2 else ".coverage")
    if arguments != ["guide"]:
        print(
            "footfault: `python -m footfault guide` prints how to write a test, and"
            " `python -m footfault untested [COVERAGE_DATA]` lists the places"
            " that catch a failure and that no test entered.",
            file=sys.stderr,
        )
        return 2
    print(files("footfault").joinpath("guide.md").read_text(encoding="utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
