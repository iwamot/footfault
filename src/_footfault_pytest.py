"""
The pytest plugin of footfault: a test that fails while it looks at a run
is shown with that run, and with where the calls the run failed were made.
With `-v`, what the tests that passed tried is listed at the end, with the
calls that were let through after failing many tries, and with
`-vv` the assertions they checked as well, each with the runs it was checked on.
With `--footfault-untested`, the functions of the code that do more than build what
they return, and that no test gave to `run`, are listed too.

pytest loads it in every run, so it stands outside the package: footfault is
imported only by the tests that use it.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("footfault").addoption(
        "--footfault-untested",
        action="append",
        default=[],
        metavar="SOURCE",
        help="list the functions of this folder or file that do more than build what"
        " they return, and that no test gave to `run` as the target",
    )
    parser.addini(
        "footfault_pure",
        "modules and functions that only build what they return, for"
        " --footfault-untested, one a line",
        type="linelist",
    )


def pytest_configure(config: pytest.Config) -> None:
    for source in _sources(config):
        if not source.exists():
            raise pytest.UsageError(
                f"--footfault-untested: there is no file or folder {source}"
            )


def _sources(config: pytest.Config) -> list[Path]:
    here = config.invocation_params.dir
    return [
        (here / source).resolve() for source in config.getoption("footfault_untested")
    ]


def pytest_runtest_setup() -> None:
    if "footfault" in sys.modules:
        from footfault._runs import forget_latest

        forget_latest()


def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> None:
    if "footfault" not in sys.modules:
        return
    from footfault._runs import assertions, let_through, name_latest, tally, targets

    if call.when == "call" and (ran := targets()):
        item.user_properties.append(("footfault targets", ran))
    if call.excinfo is not None:
        name_latest(call.excinfo.value, item.config.invocation_params.dir)
    elif call.when == "call" and (tried := tally()) is not None:
        # These reach the report, also from the workers of pytest-xdist.
        item.user_properties.append(("footfault", tried))
        item.user_properties.append(("footfault let through", let_through()))
        item.user_properties.append(("footfault assertions", assertions()))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    _tell_untested(terminalreporter)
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


def _tell_untested(terminalreporter: pytest.TerminalReporter) -> None:
    config = terminalreporter.config
    sources = _sources(config)
    if not sources:
        return
    from footfault._effects_logic import without_a_test
    from footfault._effects_service import files_in, functions_in

    tested = {
        (file, name)
        for reports in terminalreporter.stats.values()
        for report in reports
        if isinstance(report, pytest.TestReport)
        for kept, ran in report.user_properties
        if kept == "footfault targets" and isinstance(ran, list | tuple)
        for file, name in ran
    }
    here = config.invocation_params.dir.resolve()
    terminalreporter.section("functions with no footfault test")
    for source in sources:
        root = here if source.is_relative_to(here) else source.parent
        found = functions_in(
            files_in(source), root=root, pure=config.getini("footfault_pure")
        )
        for line in without_a_test(found, tested, root):
            terminalreporter.line(line)
