"""Run code once for each way one of its outside calls can fail."""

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
    "raises",
    "restores",
    "returns",
]
