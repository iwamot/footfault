"""What the documents show is what happens."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()
DOCS = {path.name: path.read_text() for path in (ROOT / "docs").glob("*.md")}


def blocks(text: str, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```", text, re.DOTALL | re.MULTILINE)


def test_the_quick_start_fails_as_shown_and_passes_once_fixed(
    pytester: pytest.Pytester,
):
    broken, fixed, *_ = blocks(README, "python")
    (shown,) = blocks(README, "text")

    pytester.makepyfile(test_publish=broken)
    failed = pytester.runpytest_inprocess()
    test = broken[broken.index("def test_") :]
    bucket = broken[: broken.index("def publish")]
    pytester.makepyfile(test_publish_fixed=f"{bucket}{fixed}\n\n{test}")
    passed = pytester.runpytest_inprocess("test_publish_fixed.py")

    failed.stdout.fnmatch_lines(
        [line.replace("[", "[[]") for line in shown.split("\n...\n")[0].splitlines()]
    )
    # Of the failure alone: a summary that is not cut, as in CI, repeats them.
    notes = re.compile(r"^E +(footfault: .*)$", re.MULTILINE)
    assert notes.findall(failed.stdout.str()) == notes.findall(shown)
    passed.assert_outcomes(passed=1)


@pytest.mark.parametrize("number", range(3))
def test_the_examples_pass(number: int, pytester: pytest.Pytester):
    pytester.makepyfile(test_example=blocks(DOCS["examples.md"], "python")[number])

    passed = pytester.runpytest_subprocess()

    outcomes = passed.parseoutcomes()
    assert outcomes.pop("passed") > 0
    assert set(outcomes) <= {"subtests passed"}


def anchors(text: str) -> set[str]:
    """The names GitHub gives the headings, to link to them by."""
    prose = re.sub(r"^```.*?^```", "", text, flags=re.DOTALL | re.MULTILINE)
    headings = re.findall(r"^#+ (.*)$", prose, re.MULTILINE)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    }


def test_the_links_between_the_documents_lead_somewhere():
    home = "https://github.com/iwamot/footfault/blob/main/docs/"
    linked = re.findall(r"\]\(([^)]+)\)", README)
    links = [link.removeprefix(home) for link in linked if link.startswith(home)]
    links += [
        link if not link.startswith("#") else name + link
        for name, text in DOCS.items()
        for link in re.findall(r"\]\(([^)]+)\)", text)
        if not link.startswith("http")
    ]

    assert links
    for link in links:
        name, _, anchor = link.partition("#")
        assert name in DOCS, link
        assert not anchor or anchor in anchors(DOCS[name]), link
