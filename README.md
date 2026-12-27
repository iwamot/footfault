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

In the test, a `Patch` is an outside call with the ways it can fail, and `run` runs the code, its target, once with nothing failing and then once for each failure. After each run, `result.return_value` is what the target returned.

```python
from footfault import Failure, Patch, run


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
    for result in run(
        lambda: publish(bucket),
        [Patch(bucket.put, failures=[Failure(OSError)])],
        reset=[bucket],
    ):
        assert bucket.objects == ({"a", "b"} if result.return_value else set())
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

A test has three parts: the outside calls, the ways they fail, and what must hold.

```python
import subprocess

from footfault import Failure, Patch, run

import mytool

RUN = Patch(
    subprocess.run,
    fake=lambda args, **_: subprocess.CompletedProcess(args, 0, "", ""),
    failures=[
        Failure(subprocess.CompletedProcess([], 1, "", "boom"), label="exit 1"),
        Failure(subprocess.TimeoutExpired("uv", 180)),
        Failure(FileNotFoundError),
    ],
)


def test_every_failing_call_is_reported_not_raised():
    for result in run(lambda: mytool.audit("uv.lock"), [RUN]):
        assert result.return_value.exit_code in (0, 2)
```

**`Patch(function, fake=, failures=)`** is an outside call: the function or the method itself, which is replaced while the code runs, however the code imports it. `fake` is called with the call's arguments, and returns what the call returns when it does not fail. Without it, the real one is called: leave it out for a method of a fake you wrote, or for a file in a temporary directory. Async functions, generators, and context managers work too.

**A failure** is one way the call fails:

| | |
|---|---|
| `Failure(TimeoutError)`, `Failure(httpx.ReadTimeout("timed out"))` | An exception, or the class of one: the call raises it. |
| `Failure(half_written)` | A function: it runs in place of the call, with its arguments. |
| `Failure(httpx.Response(503))` | Anything else: the call returns it, for failures reported in the return value. |
| `label="exit 1"` | Added to any of these: how the failure is named in the output, in place of the exception, the value, or the name of the function. |
| `when=lambda args, **_: args[0] == "git"` | Added to any of these: only the calls for which this is true fail. Here, only `git` among the programs that `subprocess.run` runs. |

For a call that does part of its work, such as a file written halfway, [write a failure of your own](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#write-a-failure-of-your-own).

**`run(target, patches, reset=, before=)`** calls `target` once per run and yields a `Result` after each, the one with nothing failing first. `reset` lists what a run changes, such as a fake: each is put back as it was ahead of every run. `before` is a function called ahead of each run, for anything else, such as a cache to clear. If `target` returns a coroutine, `run` runs it, so the test itself is a plain function.

**What must hold** is what you assert in the loop, on `result.return_value` (what `target` returned) and on what the run left behind. An exception that `target` lets out ends the test, naming the run. Where raising is right, catch it in `target` and return it:

```python
def target():
    try:
        return load_config(client)
    except ConfigError as error:
        return error
```

An assertion can depend on what failed: `if not result.failed_calls(to=bucket.delete):` skips the runs in which a call to `delete` failed.

**Several assertions** can be checked on the same runs. Write each as a function named after what must hold, and give them to `check`. Here are the two promises of `publish` from the quick start:

```python
from footfault import check


def test_publish_keeps_its_promises():
    bucket = Bucket()

    def true_means_both_are_there(result):
        if result.return_value:
            assert bucket.objects == {"a", "b"}

    def false_means_neither_is_there(result):
        if not result.return_value:
            assert bucket.objects == set()

    check(
        run(
            lambda: publish(bucket),
            [Patch(bucket.put, failures=[Failure(OSError)])],
            reset=[bucket],
        ),
        true_means_both_are_there,
        false_means_neither_is_there,
    )
```

`check` calls every assertion after every run, and a test that fails [names the assertions that broke](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#check-the-assertions). Leave out the runs an assertion says nothing about with `if`: an assertion that gets to its `assert` in no run is reported too.

**Retries, clean-ups, and error messages** are called only after a failure. They are failed too: a call the code tries again fails once, and in another run until the code gives up.

**Several calls to one patched function**, such as a search of each store, fail one at a time, and then all in one run, as when the service is down.

**To see what is tested**, print the first result: `print(next(run(target, patches)).explain())` lists the calls that the other runs fail, and the files, programs, and connections the code used that you gave no patch for. `pytest -v` ends with how many runs each test made, and what they failed.

## Going further

| Read | When |
|---|---|
| `python -m footfault guide` | You want the steps of writing a test, from finding the promises to checking that the test can fail. It prints them, for the version installed |
| `python -m footfault untested` | You want to know where to aim the next test. After the tests ran under coverage, as with `pytest --cov`, it lists each `except` that no test entered. |
| [Examples](https://github.com/iwamot/footfault/blob/main/docs/examples.md) | You want a whole test to start from: an HTTP client, a script that runs programs (with unittest), an async bot |
| [Writing tests that find bugs](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md) | You are choosing the failures and the assertions, or reading what a failing test shows |
| [Patches](https://github.com/iwamot/footfault/blob/main/docs/patches.md) | The calls are async, streams, or made from threads; a call is not replaced; or you got `InconsistentCallsError` or `NoCallToFailError` |
| [Reference](https://github.com/iwamot/footfault/blob/main/docs/reference.md) | You want to know exactly what an argument or an attribute does |

## What it finds

In a study of failures that took distributed systems down, "the majority of catastrophic failures could easily have been prevented by performing simple testing on error handling code" ([Yuan et al., OSDI '14](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/yuan)). These are kinds of bug footfault has found in real code:

- **Something left open** when the code stops early because a later call failed. ([collmbo#1313](https://github.com/iwamot/collmbo/pull/1313))
- **One failure taken for another**: a dropped connection was taken to mean that a credential was revoked, and the credential was deleted. ([collmbo#1315](https://github.com/iwamot/collmbo/pull/1315), [collmbo#1320](https://github.com/iwamot/collmbo/pull/1320))
- **A failure reported as an answer**: "nothing found", when every search had failed. ([collmbo#1316](https://github.com/iwamot/collmbo/pull/1316)) A command that could not read its files exited with the code for "found something". ([uv-override-prune#515](https://github.com/iwamot/uv-override-prune/pull/515))
- **Something else done where a retry was due**: when closing a message with a failure note timed out, the note was posted anew rather than the close tried again, so it could be there twice. ([cobito#76](https://github.com/iwamot/cobito/pull/76))
- **Something left half done**: a write that stopped partway, as on a full disk, left a file cut short. ([uv-override-prune#496](https://github.com/iwamot/uv-override-prune/pull/496))
- **A failure that escapes** from a clean-up step, after the work itself went through.

## How it compares

- **A mock with a side effect** fails the call you name in the scenario you wrote. footfault finds the calls by running the code, and fails every one.
- **Property-based testing**, as with Hypothesis, varies the inputs. footfault varies what fails, and always makes the same runs. The two combine: loop over the inputs, and call `run` for each.
- **Chaos tools** break the network or a service around a running system. footfault works inside a test, on your code alone.

SQLite is tested this way: [its tests](https://sqlite.org/testing.html) make the first memory allocation or disk operation fail, then the second, and so on: once alone, and once with every later one failing too.

## License

MIT
