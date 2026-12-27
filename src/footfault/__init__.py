"""Run code once for each way one of its outside calls can fail.

`python -m footfault guide` prints how to write a test with it, step by step.
"""

from __future__ import annotations

from footfault._check import check
from footfault._runs import (
    Call,
    Failure,
    InconsistentCallsError,
    NoCallToFailError,
    Patch,
    Result,
    run,
)

try:
    from footfault._version import __version__
except ImportError:
    __version__ = "0.0.0+unknown"

__all__ = [
    "Call",
    "Failure",
    "InconsistentCallsError",
    "NoCallToFailError",
    "Patch",
    "Result",
    "__version__",
    "check",
    "run",
]
