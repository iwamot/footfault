"""
The pytest plugin of footfault: a test that fails while it looks at a case
is shown with that case, and with where the calls the run failed were made.
With `-v`, what the tests that passed tried is listed at the end.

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
    if "footfault" not in sys.modules:
        return
    from footfault._cases import name_latest, tally

    if call.excinfo is not None:
        name_latest(call.excinfo.value, item.config.invocation_params.dir)
    elif call.when == "call" and (tried := tally()) is not None:
        # These reach the report, also from the workers of pytest-xdist.
        item.user_properties.append(("footfault", tried))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if terminalreporter.config.get_verbosity() < 1:
        return
    tried = [
        f"{report.nodeid}: {said}"
        for report in terminalreporter.getreports("passed")
        for name, said in report.user_properties
        if name == "footfault"
    ]
    if tried:
        terminalreporter.section("footfault")
        for line in tried:
            terminalreporter.line(line)
