"""What the documents show is what happens."""

from __future__ import annotations

import re
import runpy
import sys
from pathlib import Path

import pytest

from footfault import Failure, Patch, run
from footfault.__main__ import main

pytest_plugins = ["pytester"]

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()
DOCS = {path.name: path.read_text() for path in (ROOT / "docs").glob("*.md")}
GUIDE = (ROOT / "src" / "footfault" / "guide.md").read_text()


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


def test_the_promises_of_the_quick_start_are_named_when_broken_and_kept_once_fixed(
    pytester: pytest.Pytester,
):
    broken, fixed, *_ = blocks(README, "python")
    (together,) = [block for block in blocks(README, "python") if "check(" in block]
    bucket = broken[: broken.index("def publish")]
    publish = broken[broken.index("def publish") : broken.index("def test_")]

    pytester.makepyfile(test_publish_together=f"{bucket}{publish}{together}")
    failed = pytester.runpytest_inprocess()
    pytester.makepyfile(test_publish_together_fixed=f"{bucket}{fixed}\n\n{together}")
    passed = pytester.runpytest_inprocess("test_publish_together_fixed.py")

    failed.stdout.fnmatch_lines(
        [
            "E * 1 broken, of 2 assertions: false means neither is there",
            "E * ok: true means both are there, in 1 run",
            "E * broken: false means neither is there, in 1 of 2 runs, the first:",
            "E *     call #1 to Bucket.put('b') failing with OSError()",
        ]
    )
    passed.assert_outcomes(passed=1)


@pytest.mark.parametrize("number", range(3))
def test_the_examples_pass(number: int, pytester: pytest.Pytester):
    pytester.makepyfile(test_example=blocks(DOCS["examples.md"], "python")[number])

    passed = pytester.runpytest_subprocess()

    outcomes = passed.parseoutcomes()
    assert outcomes.pop("passed") > 0
    assert not outcomes


def test_running_the_package_prints_the_guide(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(sys, "argv", ["footfault", "guide"])

    with pytest.raises(SystemExit) as ended:
        runpy.run_module("footfault", run_name="__main__")

    assert ended.value.code == 0
    assert capsys.readouterr().out == GUIDE


def test_the_test_in_the_guide_passes_and_fails_once_the_code_is_broken(
    pytester: pytest.Pytester,
):
    (test,) = blocks(GUIDE, "python")
    broken = test.replace("            store.delete(name)\n", "            pass\n")
    assert broken != test

    pytester.makepyfile(test_guide=test)
    passed = pytester.runpytest_inprocess()
    pytester.makepyfile(test_guide_broken=broken)
    failed = pytester.runpytest_inprocess("test_guide_broken.py")

    passed.assert_outcomes(passed=1)
    failed.assert_outcomes(failed=1)
    failed.stdout.fnmatch_lines(
        ["*call #1 to Store.put('index', b'...') failing with TimeoutError()"]
    )


def test_the_log_of_the_failing_run_follows_the_last_mark(pytester: pytest.Pytester):
    (mark,) = [
        block
        for block in blocks(DOCS["writing-tests.md"], "python")
        if "next run" in block
    ]
    pytester.makepyfile(
        f"""
import logging
from types import SimpleNamespace

from footfault import Failure, Patch, run

bucket = SimpleNamespace(objects=[], put=lambda name: None)


{mark}

def upload():
    for name in ("a", "b", "c"):
        try:
            bucket.put(name)
        except OSError:
            logging.warning("lost %s", name)


def test_upload():
    put = Patch(bucket.put, failures=[Failure(OSError)])
    for result in run(upload, [put], reset=[mark]):
        assert not any(call.args == ("b",) for call in result.failed_calls())
"""
    )

    shown = pytester.runpytest_inprocess().stdout.str()
    without_log = pytester.runpytest_inprocess("--show-capture=no").stdout.str()

    *_, last = shown.split("---- next run")
    assert "lost a" in shown
    assert "lost b" in last
    assert "lost a" not in last
    assert "lost" not in without_log
    assert "footfault: call #1 to" in without_log


def test_the_endings_show_a_bug_with_no_assertion_written(
    pytester: pytest.Pytester,
):
    (listing,) = [
        block
        for block in blocks(DOCS["writing-tests.md"], "python")
        if block.startswith("endings = {}")
    ]
    script = pytester.makepyfile(
        f"""
from types import SimpleNamespace

from footfault import Failure, Patch, run

bucket = SimpleNamespace(objects=[])
bucket.put = bucket.objects.append
prepare = bucket.objects.clear


def target():
    try:
        bucket.put("a")
        bucket.put("b")
    except OSError:
        return "nothing was stored"
    return "stored"


patches = [Patch(bucket.put, failures=[Failure(OSError)])]
{listing}"""
    )

    shown = pytester.runpython(script).outlines

    assert [line for line in shown if not line.startswith(" ")] == [
        "stored, left ['a', 'b']",
        "nothing was stored, left []",
        "nothing was stored, left ['a']",
    ]


def anchors(text: str) -> set[str]:
    """The names GitHub gives the headings, to link to them by."""
    prose = re.sub(r"^```.*?^```", "", text, flags=re.DOTALL | re.MULTILINE)
    headings = re.findall(r"^#+ (.*)$", prose, re.MULTILINE)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    }


@pytest.mark.parametrize("name", ["patches.md", "examples.md", "writing-tests.md"])
def test_a_document_that_lists_its_sections_lists_each_in_order(name: str):
    prose = re.sub(r"^```.*?^```", "", DOCS[name], flags=re.DOTALL | re.MULTILINE)
    opening, *_ = re.split(r"^## ", prose, maxsplit=1, flags=re.MULTILINE)

    listed = re.findall(r"^- \[(.+?)\]\(#", opening, re.MULTILINE)

    assert listed == re.findall(r"^## (.*)$", prose, re.MULTILINE)


def test_the_links_between_the_documents_lead_somewhere():
    home = "https://github.com/iwamot/footfault/blob/main/docs/"
    linked = re.findall(r"\]\(([^)]+)\)", README)
    links = [link.removeprefix(home) for link in linked if link.startswith(home)]
    links += re.findall(rf"{re.escape(home)}(\S+)", GUIDE)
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


def test_the_guide_is_printed_whole_or_the_failure_is_told(
    capsys: pytest.CaptureFixture[str],
):
    patches = [Patch(Path.read_text, failures=[Failure(FileNotFoundError("no guide"))])]
    for result in run(main, patches, args=[["guide"]]):
        printed = capsys.readouterr().out
        if result.failures():
            assert [result.raised] == [each.effect for each in result.failures()]
            assert printed == ""
        else:
            assert result.return_value == 0
            assert printed == GUIDE
