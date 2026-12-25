"""Run code once for each way one of its outside calls can fail.

`python -m footfault` prints how to write a test with it, step by step.
"""

from __future__ import annotations

from footfault._cases import (
    Boundary,
    Call,
    Case,
    Failure,
    NoBoundaryCalled,
    RunsDiffer,
    cases,
    raises,
    returns,
)
from footfault._promises import check, only_when
from footfault._restores import restores

try:
    from footfault._version import __version__
except ImportError:
    __version__ = "0.0.0+unknown"

__all__ = [
    "Boundary",
    "Call",
    "Case",
    "Failure",
    "NoBoundaryCalled",
    "RunsDiffer",
    "__version__",
    "cases",
    "check",
    "only_when",
    "raises",
    "restores",
    "returns",
]
