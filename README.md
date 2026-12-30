# footfault

[![pypi](https://img.shields.io/pypi/v/footfault.svg)](https://pypi.org/project/footfault/)
[![python](https://img.shields.io/pypi/pyversions/footfault.svg)](https://pypi.org/project/footfault/)

> **No longer maintained.** The published versions stay on PyPI, but there will be no new ones, and neither fixes nor dependency updates.

Test what your code does when the calls it makes to the outside world fail.

You name the outside calls, such as a subprocess, an HTTP request, or a write to a bucket, and the ways each can fail. footfault runs your code once with nothing failing, then again for each call and each way it can fail. After every run, your test checks what must hold: nothing is left open, nothing is sent twice, a failure is reported as one.

You do not pick which call fails, so a call added to the code later is tested too.

## Quick start

```sh
pip install footfault
```

It needs Python 3.12 or later, and works with pytest, unittest, or any other test runner.

`publish` puts two objects in a bucket. It promises that both are there when it returns `True`, and neither when it returns `False`. The test says which outside call can fail with `Patch`, and `run` calls the target, the function under test, once for each failure:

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
        publish,
        args=[bucket],
        patches=[Patch(bucket.put, failures=[Failure(OSError)])],
        reset=[bucket],
    ):
        assert bucket.objects == ({"a", "b"} if result.return_value else set())
```

Run it with `pytest test_publish.py`. `publish` runs three times: with nothing failing, with the first `put` failing, and with the second. The last one breaks the promise:

```text
E           AssertionError: assert {'a'} == set()
...
E           footfault: call #1 to Bucket.put('b') failing with OSError()
E           footfault: call #1 was made at test_publish.py:18 in publish
E           footfault: after that: no more calls
E           footfault: the target returned False
```

The second `put` failed (calls are counted from 0), and `"a"` was never deleted. With a clean-up, every run passes:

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

### Name the calls and how they fail

```python
RUN = Patch(
    subprocess.run,
    fake=lambda args, **_: subprocess.CompletedProcess(args, 0, "", ""),
    failures=[
        Failure(subprocess.TimeoutExpired("uv", 180)),
        Failure(FileNotFoundError),
        Failure(subprocess.CompletedProcess([], 1, "", "boom"), label="exit 1"),
    ],
)
```

A `Patch` takes the function or the method itself, and replaces it however the code imports it. `fake` answers when the call does not fail. Leave it out to call the real one, such as a method of a fake you wrote.

A `Failure` takes what happens instead:

| | |
|---|---|
| `Failure(TimeoutError)` | An exception, or the class of one, is raised. |
| `Failure(httpx.Response(503))` | A value is returned. |
| `Failure(half_written)` | [A function of your own](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#write-a-failure-of-your-own) runs in place of the call. |

`label` names the failure in the output, and `when` picks the calls it applies to.

### Say what must hold

`run` yields a `Result` after each run. Look at `result.return_value`, which is what the target returned, at `result.raised`, which is what it raised, and at what the run left behind.

To check several promises, write each as a function and give them to `check`. These are the two of `publish`:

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
            publish,
            args=[bucket],
            patches=[Patch(bucket.put, failures=[Failure(OSError)])],
            reset=[bucket],
        ),
        true_means_both_are_there,
        false_means_neither_is_there,
    )
```

A failing test [names the promises that broke](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#check-the-assertions).

- **`args` and `kwargs`** are what to call the target with. [Where a run uses them up](https://github.com/iwamot/footfault/blob/main/docs/reference.md#what-the-target-is-called-with), give a function that makes them.
- **`reset`** lists what to put back ahead of each run: a fake, or a function that does it, such as `lookup.cache_clear`.
- **When what must hold depends on what failed**, ask the result: `if not result.failed_calls(to=bucket.delete):`.
- **Where raising is right**, say so: `assert isinstance(result.raised, OSError)`. An exception that the test does not look at ends it.
- **Async code works too.** Give an `async def` as the target, and write the test as a plain function.

### What gets failed

Each call fails on its own. Retries, clean-ups, and error reports, which are called only after a failure, fail too. When several calls are to one function, they also fail all at once, as when a service is down.

To see the calls, and what the code used that you gave no patch for:

```python
print(next(run(target, patches)).explain())
```

## Going further

| | |
|---|---|
| [Examples](https://github.com/iwamot/footfault/blob/main/docs/examples.md) | Whole tests to start from: an HTTP client, a script that runs programs, an async bot |
| [Writing tests that find bugs](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md) | Choosing failures and assertions, and reading a failing test |
| [Patches](https://github.com/iwamot/footfault/blob/main/docs/patches.md) | Async code, threads, and streams, and what to do about `NoCallToFailError` and `InconsistentCallsError` |
| [Reference](https://github.com/iwamot/footfault/blob/main/docs/reference.md) | Every argument and attribute |
| `python -m footfault guide` | The steps of writing a test, printed for you or your coding agent |
| `pytest --footfault-untested src` | [Each function](https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md#find-what-has-no-test) that does more than build what it returns, and that no test runs |

## What it finds

In a study of failures that took distributed systems down, "the majority of catastrophic failures could easily have been prevented by performing simple testing on error handling code" ([Yuan et al., OSDI '14](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/yuan)). footfault has found these in real code:

- **Something left open** when the code stops early because a later call failed. ([collmbo#1313](https://github.com/iwamot/collmbo/pull/1313))
- **One failure taken for another**: a dropped connection was taken to mean that a credential was revoked, and the credential was deleted. ([collmbo#1315](https://github.com/iwamot/collmbo/pull/1315), [collmbo#1320](https://github.com/iwamot/collmbo/pull/1320))
- **A failure reported as an answer**: "nothing found", when every search had failed. ([collmbo#1316](https://github.com/iwamot/collmbo/pull/1316)) A command that could not read its files exited with the code for "found something". ([uv-override-prune#515](https://github.com/iwamot/uv-override-prune/pull/515))
- **Something else done where a retry was due**: when closing a message with a failure note timed out, the note was posted anew rather than the close tried again, so it could be there twice. ([cobito#76](https://github.com/iwamot/cobito/pull/76))
- **Something left half done**: a write that stopped partway, as on a full disk, left a file cut short. ([uv-override-prune#496](https://github.com/iwamot/uv-override-prune/pull/496))
- **A failure that escapes** from a clean-up step, after the work itself went through.

## How it compares

- **A mock with a side effect** fails the call you name in the scenario you wrote. footfault finds the calls by running the code, and fails every one.
- **Property-based testing**, as with Hypothesis, varies the inputs. footfault varies what fails. The two combine: call `run` for each input.
- **Chaos tools** break the network or a service around a running system. footfault works inside a test, on your code alone.

SQLite is tested this way: [its tests](https://sqlite.org/testing.html) make the first memory allocation or disk operation fail, then the second, and so on: once alone, and once with every later one failing too.

## License

MIT
