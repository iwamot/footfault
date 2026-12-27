"""The handlers no test entered, as `python -m footfault untested` lists them."""

from __future__ import annotations

import sys
from itertools import product

import pytest

from footfault._untested import Handler, handlers, report, untested

pytest_plugins = ["pytester"]

SOURCE = """\
import json

try:
    import fast
except ImportError:
    fast = None


class Store:
    def save(self, name):
        try:
            self.put(name)
        except OSError as error:
            log(error)
            raise
        except (KeyError, ValueError):
            return None
        except:
            self.close(
                name,
            )

    async def load(self, name):
        try:
            return await self.get(name)
        except* TimeoutError:
            def later():
                return None
            return later
"""

HANDLERS = [
    Handler(line=5, catches="ImportError", inside="", first=6, last=6),
    Handler(line=13, catches="OSError", inside="Store.save", first=14, last=15),
    Handler(
        line=16,
        catches="(KeyError, ValueError)",
        inside="Store.save",
        first=17,
        last=17,
    ),
    Handler(line=18, catches="", inside="Store.save", first=19, last=21),
    Handler(line=26, catches="TimeoutError", inside="Store.load", first=27, last=29),
]


def test_every_except_of_a_file_is_found_with_where_it_is_and_what_it_does():
    assert handlers(SOURCE) == HANDLERS


def test_a_file_with_no_except_has_no_handler():
    assert handlers("def save():\n    return 1\n") == []
    assert untested("def save():\n    return 1\n", {1, 2}) == []


def test_a_handler_is_entered_by_any_line_of_what_it_does_and_by_no_other():
    # Every set of the lines around and in the first three handlers: one is
    # entered just when a line of its own was executed.
    lines = [4, 5, 6, 12, 13, 14, 15, 16, 17]
    for chosen in product([False, True], repeat=len(lines)):
        executed = {line for line, on in zip(lines, chosen, strict=True) if on}
        missed = untested(SOURCE, executed)
        for handler in HANDLERS[:3]:
            own = set(range(handler.first, handler.last + 1))
            assert (handler in missed) == (not own & executed), executed
        assert HANDLERS[3] in missed and HANDLERS[4] in missed


def test_a_statement_over_several_lines_enters_by_any_of_them():
    for line in (19, 20, 21):
        assert HANDLERS[3] not in untested(SOURCE, {line})


def test_the_report_names_each_handler_and_counts_them_of_all():
    told = report(
        {
            "b.py": (2, [HANDLERS[3]]),
            "a.py": (3, [HANDLERS[0], HANDLERS[1]]),
            "c.py": (4, []),
        }
    )
    assert told.splitlines() == [
        "a.py:5 except ImportError",
        "a.py:13 except OSError, in Store.save",
        "b.py:18 except, in Store.save",
        "3 of 9 places that catch a failure were entered by no test.",
    ]


def test_the_report_of_nothing_missed_is_the_count_alone():
    assert report({"a.py": (2, [])}) == (
        "0 of 2 places that catch a failure were entered by no test."
    )


SHOP = """\
def price(text):
    try:
        return int(text)
    except ValueError:
        return 0


def stock(shelf, name):
    try:
        return shelf[name]
    except KeyError:
        return 0
"""

SHOP_TEST = """\
from shop import price, stock


def test_price():
    assert price("3") == 3
    assert price("three") == 0


def test_stock():
    assert stock({"tea": 2}, "tea") == 2
"""


def test_the_command_lists_what_the_tests_under_coverage_did_not_enter(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(shop=SHOP, test_shop=SHOP_TEST)
    pytester.runpytest_subprocess("--cov=shop", "-p", "no:cacheprovider")

    ran = pytester.run(sys.executable, "-m", "footfault", "untested")

    assert ran.ret == 0
    assert ran.outlines == [
        "shop.py:11 except KeyError, in stock",
        "1 of 2 places that catch a failure were entered by no test.",
    ]


def test_the_command_says_what_to_run_first_where_there_is_no_coverage_data(
    pytester: pytest.Pytester,
):
    ran = pytester.run(sys.executable, "-m", "footfault", "untested")

    assert ran.ret == 2
    assert ran.outlines == []
    assert "no coverage data at .coverage" in ran.stderr.str()
    assert "pytest --cov" in ran.stderr.str()


@pytest.mark.parametrize("given", [[], ["untestde"], ["guide", "more"]])
def test_the_command_tells_what_it_can_do_when_not_asked_for_either(
    given: list[str], pytester: pytest.Pytester
):
    ran = pytester.run(sys.executable, "-m", "footfault", *given)

    assert ran.ret == 2
    assert ran.outlines == []
    assert "`python -m footfault guide`" in ran.stderr.str()
    assert "python -m footfault untested [COVERAGE_DATA]" in ran.stderr.str()
