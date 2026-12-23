"""
The pytest plugin of footfault: a test that fails while it looks at a case
is shown with that case, and with where the calls the run failed were made.

pytest loads it in every run, so it stands outside the package: footfault is
imported only by the tests that use it.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


def pytest_runtest_setup() -> None:
    if "footfault" in sys.modules:
        from footfault._cases import forget_latest

        forget_latest()


def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> None:
    if call.excinfo is not None and "footfault" in sys.modules:
        from footfault._cases import name_latest

        name_latest(call.excinfo.value, item.config.invocation_params.dir)
