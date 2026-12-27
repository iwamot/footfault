"""
The pytest plugin of footfault: a test that fails while it looks at a run
is shown with that run, and with where the calls the run failed were made.
With `-v`, what the tests that passed tried is listed at the end, with the
calls that were let through after failing many tries, and with
`-vv` the assertions they checked as well, each with the runs it was checked on.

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
        from footfault._runs import forget_latest

        forget_latest()


def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> None:
    if "footfault" not in sys.modules:
        return
    from footfault._runs import assertions, let_through, name_latest, tally

    if call.excinfo is not None:
        name_latest(call.excinfo.value, item.config.invocation_params.dir)
    elif call.when == "call" and (tried := tally()) is not None:
        # These reach the report, also from the workers of pytest-xdist.
        item.user_properties.append(("footfault", tried))
        item.user_properties.append(("footfault let through", let_through()))
        item.user_properties.append(("footfault assertions", assertions()))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    verbosity = terminalreporter.config.get_verbosity()
    if verbosity < 1:
        return
    tried: list[str] = []
    for report in terminalreporter.getreports("passed"):
        said = dict(report.user_properties)
        if "footfault" in said:
            tried.append(f"{report.nodeid}: {said['footfault']}")
            tried += [f"    {line}" for line in said["footfault let through"]]
            if verbosity > 1:
                tried += [f"    {line}" for line in said["footfault assertions"]]
    if tried:
        terminalreporter.section("footfault")
        for line in tried:
            terminalreporter.line(line)
