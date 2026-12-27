# footfault

[![pypi](https://img.shields.io/pypi/v/footfault.svg)](https://pypi.org/project/footfault/)
[![python](https://img.shields.io/pypi/pyversions/footfault.svg)](https://pypi.org/project/footfault/)

Test what your code does when the calls it makes to the outside world fail.

You name the outside calls (a subprocess, an HTTP request, a write to a bucket) and the ways each can fail. footfault runs your code once with nothing failing to see which calls it makes, then runs it again for each call and each way it can fail. Your test checks, after every run, what the code promises whatever fails: nothing is left open, nothing is sent twice, a failure is reported as one.

You do not pick the calls to fail, so a call added to the code later is tested too.

## Quick start

```sh
pip install footfault
```

It needs Python 3.12 or later and nothing else, and works with pytest, unittest, or any other test runner.

`publish` puts two objects in a bucket. It promises that both are there when it returns `True`, and neither when it returns `False`.

In the test, a `Boundary` is an outside call with the ways it can fail, and `cases` runs the code, its target, once with nothing failing and then once for each failure. After each run, `case.result` is what the target returned.

```python
from footfault import Boundary, cases, raises, restores


class Bucket:
    def __init__(self):
        self.objects = set()

    def put(self, name):
        self.objects.add(name)

    def delete(self, name):
        self.objects.discard(name)


def publish(bucket):
    try:
        bucket.put("a")
        bucket.put("b")
    except OSError:
        return False
    return True


def test_publish_leaves_all_or_nothing():
    bucket = Bucket()
    for case in cases(
        lambda: publish(bucket),
        [Boundary(bucket, "put", failures=[raises(OSError)])],
        before=restores(bucket),
    ):
        assert bucket.objects == ({"a", "b"} if case.result else set())
```

Save it as `test_publish.py` and run `pytest test_publish.py`. `publish` runs three times: with nothing failing, with the first `put` failing, and with the second. The last one breaks the promise:

```text
E           AssertionError: assert {'a'} == set()
...
E           footfault: call #1 to Bucket.put('b') failing with OSError()
E           footfault: call #1 was made at test_publish.py:18 in publish
E           footfault:     from test_publish.py:27 in <lambda>
E           footfault: after that: no more calls
E           footfault: the target returned False
```

The second `put` failed (calls are counted from 0), and the code never deleted `"a"`. With the clean-up added, every run passes:

```python
def publish(bucket):
    done = []
    try:
        for name in ("a", "b"):
            bucket.put(name)
            done.append(name)
    except OSError:
        for name in done:
            bucket.delete(name)
        return False
    return True
```

## Writing a test

A test has three parts: the outside calls, the ways they fail, and the promise.

```python
import subprocess

from footfault import Boundary, cases, raises, returns

import mytool

RUN = Boundary(
    subprocess,
    "run",
    answer=lambda args, **_: subprocess.CompletedProcess(args, 0, "", ""),
    failures=[
        returns("exit 1", lambda: subprocess.CompletedProcess([], 1, "", "boom")),
        raises(lambda: subprocess.TimeoutExpired("uv", 180)),
        raises(FileNotFoundError),
    ],
)


def test_every_failing_call_is_reported_not_raised():
    for case in cases(lambda: mytool.audit("uv.lock"), [RUN]):
        assert case.result.exit_code in (0, 2)
```

**`Boundary(owner, name, answer=, failures=)`** is an outside call: `owner.name` is replaced while the code runs. `answer` is called with the call's arguments, and returns what the call returns when it does not fail. Without it, the real `owner.name` is called: leave it out for a method of a fake you wrote, or for a file in a temporary directory. Async functions, generators, and context managers work too.

**A failure** is one way the call fails:

| | |
|---|---|
| `raises(TimeoutError)` | The call raises it. Takes a class, or a function that builds the exception. |
| `returns("exit 1", make)` | The call returns what `make()` builds, for failures reported in the return value. |
| `answered=True` | Added to either: the call does its work first, then fails. A request that went through, but whose answer was lost. |
| `when=lambda args, **_: args[0] == "git"` | Added to either: only the calls for which this is true fail. Here, only `git` among the programs that `subprocess.run` runs. |

An exception that needs arguments is given as a function: `raises(lambda: httpx.ReadTimeout("timed out"))`. For a call that does part of its work, such as a file written halfway, [write a failure of your own](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#write-a-failure-of-your-own).

**`cases(target, boundaries, before=)`** calls `target` once per run and yields a `case` after each, the run with nothing failing first. `before` is called ahead of each run, to reset what the last one left: `restores(bucket)` makes one that puts a fake back as it was. If `target` returns a coroutine, `cases` runs it, so the test itself is a plain function.

**The promise** is what you assert in the loop, on `case.result` (what `target` returned) and on what the run left behind. An exception that `target` lets out ends the test, naming the run. Where raising is right, catch it in `target` and return it:

```python
def target():
    try:
        return load_config(client)
    except ConfigError as error:
        return error
```

A promise can depend on what failed: `if not case.failed("delete"):` skips the runs in which a call to `delete` failed.

**Several promises** can be checked on the same runs. Write each as a function named after what it promises, and give them to `check`. Here are the two promises of `publish` from the quick start:

```python
from footfault import check


def test_publish_keeps_its_promises():
    bucket = Bucket()

    def true_means_both_are_there(case):
        if case.result:
            assert bucket.objects == {"a", "b"}

    def false_means_neither_is_there(case):
        if not case.result:
            assert bucket.objects == set()

    check(
        cases(
            lambda: publish(bucket),
            [Boundary(bucket, "put", failures=[raises(OSError)])],
            before=restores(bucket),
        ),
        true_means_both_are_there,
        false_means_neither_is_there,
    )
```

`check` calls every promise after every run, and a test that fails [names the promises that broke](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#check-the-promises). Leave out the runs a promise says nothing about with `if`: a promise that gets to its `assert` in no run is reported too.

**Retries, clean-ups, and error messages** are called only after a failure. They are failed too: a call the code tries again fails once, and in another run until the code gives up.

**Several calls to one boundary**, such as a search of each store, fail one at a time, and then all in one run, as when the service is down.

**To see what is tested**, print the first case: `print(next(cases(target, boundaries)).explain())` lists the calls that the other runs fail, and the files, programs, and connections the code used that you gave no boundary for. `pytest -v` ends with how many runs each test made, and what they failed.

## Going further

| Read | When |
|---|---|
| `python -m footfault` | You want the steps of writing a test, from finding the promises to checking that the test can fail. It prints them, for the version installed |
| `python -m footfault unentered` | You want to know where to aim the next test. After the tests ran under coverage, as with `pytest --cov`, it lists each `except` that no test entered. |
| [Examples](https://github.com/iwamot/footfault/blob/main/docs/examples.md) | You want a whole test to start from: an HTTP client, a script that runs programs (with unittest), an async bot |
| [Writing tests that find bugs](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md) | You are choosing the failures and the promises, or reading what a failing test shows |
| [Boundaries](https://github.com/iwamot/footfault/blob/main/docs/boundaries.md) | The calls are async, streams, or made from threads; a call is not replaced; or you got `RunsDiffer` or `NoBoundaryCalled` |
| [Reference](https://github.com/iwamot/footfault/blob/main/docs/reference.md) | You want to know exactly what an argument or an attribute does |

## What it finds

In a study of failures that took distributed systems down, "the majority of catastrophic failures could easily have been prevented by performing simple testing on error handling code" ([Yuan et al., OSDI '14](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/yuan)). These are kinds of bug footfault has found in real code:

- **Something left open** when the code stops early because a later call failed. ([collmbo#1313](https://github.com/iwamot/collmbo/pull/1313))
- **One failure taken for another**: a dropped connection was taken to mean that a credential was revoked, and the credential was deleted. ([collmbo#1315](https://github.com/iwamot/collmbo/pull/1315), [collmbo#1320](https://github.com/iwamot/collmbo/pull/1320))
- **A failure reported as an answer**: "nothing found", when every search had failed. ([collmbo#1316](https://github.com/iwamot/collmbo/pull/1316)) A command that could not read its files exited with the code for "found something". ([uv-override-prune#515](https://github.com/iwamot/uv-override-prune/pull/515))
- **A call taken to have failed when only its answer was lost**: the message had been closed with a failure note, and the note was posted again. ([cobito#76](https://github.com/iwamot/cobito/pull/76))
- **Something left half done**: a write that stopped partway, as on a full disk, left a file cut short. ([uv-override-prune#496](https://github.com/iwamot/uv-override-prune/pull/496))
- **A failure that escapes** from a clean-up step, after the work itself went through.

## How it compares

- **A mock with a side effect** fails the call you name in the scenario you wrote. footfault finds the calls by running the code, and fails every one.
- **Property-based testing**, as with Hypothesis, varies the inputs. footfault varies what fails, and always makes the same runs. The two combine: loop over the inputs, and call `cases` for each.
- **Chaos tools** break the network or a service around a running system. footfault works inside a test, on your code alone.

SQLite is tested this way: [its tests](https://sqlite.org/testing.html) make the first memory allocation or disk operation fail, then the second, and so on: once alone, and once with every later one failing too.

## What it does not do

- It does not try every combination of failures. A run fails one call, and then what the code does about that. Calls that have nothing to do with each other fail together only when they are to one boundary, and then all of them do, from the first that the code can do without.
- It does not vary the order in which concurrent tasks run.
- It finds only what your promises say. [Break your code on purpose](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#check-that-the-test-can-fail) to see that they do.

## License

MIT
