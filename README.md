# footfault

[![pypi](https://img.shields.io/pypi/v/footfault.svg)](https://pypi.org/project/footfault/)
[![python](https://img.shields.io/pypi/pyversions/footfault.svg)](https://pypi.org/project/footfault/)

Test the failure paths of code that does I/O: fail each outside call in turn, in each way you say it can fail, and check that your code still keeps its promises.

Code that talks to the outside world (a subprocess, an HTTP API, a chat service, a bucket) has a failure path behind every call it makes, and tests usually walk only a few of them. footfault walks the one behind each call your code makes when nothing fails, for each way you say that call can fail. It runs your code once with every outside call answered and records the calls it made. Then it runs the code again for each of those calls and each of those failures, failing only that call. Your test checks, on every run, what the code promises whatever fails: that it does not raise, that it leaves nothing open, that the result is complete or says it is not. Your test need not say which calls were made in which order.

## What it catches

A study of production failures in distributed systems found that "the majority of catastrophic failures could easily have been prevented by performing simple testing on error handling code" ([Yuan et al., OSDI '14](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/yuan)). Such bugs live only on a failure path, where an example-based test seldom goes:

- **Something left open.** A stream, a response, or a connection that is closed when the code reads to the end, but not when it stops early because a later call failed. ([collmbo#1313](https://github.com/iwamot/collmbo/pull/1313))
- **One failure taken for another.** A timeout from one service handled as a timeout from another, or a dropped connection handled as a revoked credential, so the code reports the wrong thing or throws away what it should keep. ([collmbo#1313](https://github.com/iwamot/collmbo/pull/1313), [collmbo#1315](https://github.com/iwamot/collmbo/pull/1315), [collmbo#1320](https://github.com/iwamot/collmbo/pull/1320))
- **A failure reported as an answer.** A search that failed everywhere reported as one that found nothing. ([collmbo#1316](https://github.com/iwamot/collmbo/pull/1316))
- **A failure that escapes.** A clean-up step that catches one kind of error but not another, so a call that already succeeded ends in an exception.
- **Recovery that gives up, or does not.** A retry, a resend, or a note to the user that is skipped on one path, or that runs when it should not.

## Install

```sh
pip install footfault
```

footfault depends on nothing outside the standard library and works with any test runner.

## Quick start

`publish` puts two objects in a bucket and reports whether it did. Its promise: the bucket holds both objects when it reports `True`, and neither when it reports `False`.

```python
from footfault import Boundary, cases, raises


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
        before=bucket.objects.clear,
    ):
        assert bucket.objects == ({"a", "b"} if case.result else set())
```

Save it as `test_publish.py` and run it with pytest:

```sh
pytest test_publish.py
```

footfault runs `publish` three times: with no call failing, with the first `put` failing, and with the second `put` failing. The first two runs keep the promise. The third leaves `"a"` behind, and pytest shows which run that was, and where the code made the call that failed:

```text
E           AssertionError: assert {'a'} == set()
...
E           footfault: call #1 to Bucket.put failing with OSError()
E           footfault: call #1 was made at test_publish.py:18 in publish
```

Calls are counted from 0, so `call #1` is the second `put`. A test that fails only the first `put` would pass.

To keep the promise, `publish` deletes what it put before the failure:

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

The same test now passes on every run.

## Usage

Name each outside call as a `Boundary`: the object that holds it, its name, how it answers when it does not fail, and the ways it can fail. Leave out the answer to have the call answered by what it replaced, such as a fake's own method or a real part that runs in the test. An answer gets the call's arguments as the stand-in got them: with a class as the owner they start with the instance, or with the class a class method is called on, and with an instance as the owner, or for a static method, they do not. An answer that does not take them stops the runs with a `TypeError`, even when the code under test catches it. `cases` runs the code under test with those calls replaced and yields one `Case` per run, the run with no call failing first.

```python
import subprocess

from footfault import Boundary, cases, raises, returns

import mytool


LOCK = Boundary(
    subprocess,
    "run",
    answer=lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "", ""),
    failures=[
        returns("exit 1", lambda: subprocess.CompletedProcess([], 1, "", "boom")),
        raises(lambda: subprocess.TimeoutExpired("uv", 180)),
        raises(FileNotFoundError),
    ],
)


def test_every_failing_call_is_reported_not_raised():
    for case in cases(lambda: mytool.audit("uv.lock"), [LOCK]):
        assert case.result.exit_code in (0, 2)
```

- **`raises(make)`**: the call raises the exception `make` builds.
- **`returns(label, make)`**: the call returns what `make` builds, for failures a call reports in what it returns, such as an exit code or an error response. An exception from `make` itself is a mistake in the test, so it ends the runs even if the code catches it.
- **`lasting=True`**: given to `raises` or `returns`, the failure goes on: every later call to the same boundary fails the same way, as a service that has gone away does. It reaches what the code does once its retries are spent. Code that retries without end never ends under one, so give such a boundary no lasting failures.
- **`answered=True`**: given to `raises` or `returns`, the call is answered first, and the failure takes the place of what it gives back, as when a service does what it was asked and its answer is lost on the way back. Code that sends again on a timeout then does the same thing twice. It changes nothing for a call whose answer has no effect, such as one that only returns a value. An answer that raises gives the code what it raised, and the failure does not happen, though the call still holds it as its `failure`.
- **`before`**: a function `cases` calls ahead of every run, to forget what an earlier run left behind, such as a cache, or to set up what the run starts from, such as a file. It is not an `async def`, as only the target is run on an event loop: one raises `TypeError`. Its calls go to the real boundaries, so none of them is counted or failed.

Each `Case` holds the calls the run made (`calls`), the position and failure of the call it failed (`failed_at`, `failure`, `failed_call`), every call that met a failure (`failed_calls`), those of them made to one boundary (`failed("put")`, by its name, or by the `Boundary` itself), and what the code returned (`result`), which type checkers know by the type the target returns. A call holds its `boundary`, the arguments its answer got (`args`, `kwargs`; the objects themselves, so a list or dict the code changes after the call shows the change), and the failure it met (`failure`), which is None for a call that was answered; a failure holds its `label` and whether it is `lasting` or `answered`. A case's `str` names the failing call, such as `call #2 to subprocess.run failing with exit 1`, to tell you which run broke a promise. An exception that escapes the code under test gets the same text as a note, with where the code made each call the run failed, and ends the runs there. So does what stops a run that hangs, such as Ctrl-C or a time limit. When raising is what the code is meant to do on a failure, catch what it raises in the target and return it, so it is checked with the rest of the result and the runs go on.

When a test fails while it looks at a case, footfault's pytest plugin, which comes with it, names the case, and where the code made each call the run failed. With another test runner, or for a case taken out of a list, give the case as the assertion's message: `assert case.result, case`.

`cases` yields each run as soon as it ends, so a test can check state the run left behind, such as an open connection or a file, before the next run starts.

### Calls a failure brings about

A failure can make the code do more: retry, send again, or post a note saying the call failed. Those calls are answered, but not failed, unless `cases` is given `second_failures=True`. Then each run failing one call is followed by runs that also fail, in each way it can fail, each call that first failure brought about. A call is brought about by the failure when it is left over once the calls after the failure are matched, in order and from the end, with the calls the run with no call failing made after the same point. To fail as well every call the run made after the first failure, brought about by it or not, such as a second store searched after the first one failed, give `second_failures="all"`: there are as many more runs as calls after each failure.

```python
for case in cases(reply, boundaries, second_failures=True):
    assert not client.open_streams
```

Such a case also holds the second call it failed (`then_at`, `then_failure`, `then_call`), and its `str` names both, such as `call #2 to subprocess.run failing with exit 1, then call #3 to subprocess.run failing with exit 1`.

### Calls that work later

Some calls do nothing until the code uses what they give, and they fail there rather than as they are called:

- **A generator function**, async or not, is a stream: each item taken from it counts as a call that can fail, as does the step that finds the stream has ended. Its answer gives an iterable, or for an async one an async iterable. A step that fails takes its item from the answer first, as a stream whose item is lost on the way does, so `answered` makes no difference there. When the stream is closed, or a failure raises from it, the answer is closed too, so an answer can check that the code under test closes what it opens. When the answer is a generator too, it gets what the code sends or throws into the stream.
- **A function under `contextlib.contextmanager` or `asynccontextmanager`**, such as httpx's `stream`, fails as the code enters what it gives. With `answered=True`, what it gives is entered and left first. When `returns` builds something that can be entered, the code gets what entering that gives, and otherwise what `returns` builds.
- **A function that gives a coroutine**, such as an `async def` under a plain decorator, fails where the coroutine is awaited.

footfault learns what a function gives from the run the failure is planned from. An object of a library's own class that waits to be entered looks like any other, so its call fails as it is made: name a call it makes, such as the client's `send`, to fail it later.

### Async code

A boundary that is an `async def` gets a stand-in that is one too, and its answer may be a plain value or an awaitable. A target that returns a coroutine is run on a new event loop, so `cases` is called from a test that is not itself async. The loop is asyncio's: to run the target on another, such as trio's, start it in the target, as `lambda: trio.run(reply)` does.

```python
async def reply() -> None:
    await bot.reply(client, event)


for case in cases(reply, boundaries):
    assert not client.open_streams
```


### Where boundaries can live

The owner of a boundary can be a module, a class, or an instance, and footfault puts back what it replaced when each run ends. A stand-in is for the run it was made in: code that keeps one, such as in a cache or in work that outlives the run, goes on calling it afterwards, with that run's failures, so clear such a cache in `before` and end such work in the target. An instance is asked for the call before the target runs, so a property or a cached property that gives it is read then: name the class to have it read when the code reads it. Name the owner the code under test looks the call up on: a function imported with `from module import name` is looked up on the importing module, not on `module`. Give each call one boundary: two for the same call raise `ValueError` before anything runs. So does a boundary on the `__new__` a class has from `object`, which Python does not let a class go back to: name `__init__` instead. Runs replace calls the whole process sees, so a run started while another is going on, from a thread or from inside the code under test, raises `RuntimeError`; tests run in parallel go in processes of their own. When the run with no call failing calls none of the boundaries, or none of those that list failures when some do, there is nothing to fail, so `cases` raises `NoBoundaryCalled` rather than pass a test that ran the code once. A test that calls `cases` and never loops over what it gives runs nothing, and gets a `RuntimeWarning`.

Some owners cannot be given a stand-in, or are not the one the code reaches:

- **An instance the code copies or pickles**: name its class. A copy of the instance takes the stand-in along, still bound to the one it was copied from.
- **An instance that refuses it**, such as a frozen dataclass or a pydantic model: name its class.
- **A type Python lets no one change**, such as `sqlite3.Connection`: have the code use a subclass made for the test, and name that. `sqlite3.connect` takes one as `factory`.
- **A class made for each object**, as boto3 makes one for each client: name the client the code uses, or a call every client goes through, such as `botocore.client.BaseClient._make_api_call`, whose answer then sees every operation.
- **A call made in a process the code starts**, such as through a `ProcessPoolExecutor`: the stand-in is only in the process running `cases`, so fail the call that starts the work instead.

To answer calls with state, such as a chat service that remembers which messages are open, write a fake that keeps the state, and make its methods the boundaries, with no answer of their own. A fake that subclasses the real client keeps the type checker satisfied and leaves the client's own logic between the calls running for real. Where a real counterpart can run in the test's process, such as a local HTTP server, answer with it, and fail the calls on their way to it.

```python
slack = FakeSlack()
boundaries = [
    Boundary(slack, name, failures=SLACK_FAILURES)
    for name in ("chat_startStream", "chat_appendStream", "chat_stopStream")
]
```

## Choosing the failures

Name the ways each call really fails: the exceptions its library raises, and the errors its service answers with. Some common ones:

| Call | Failures |
|---|---|
| Slack Web API with `slack_sdk`'s async client | `SlackApiError` with an error code, `aiohttp.ServerDisconnectedError`, `TimeoutError` |
| AWS with `botocore` | `ClientError` with an error code such as `ThrottlingException`, `EndpointConnectionError`, `ReadTimeoutError`, `ConnectionClosedError` |
| HTTP with `httpx` | `httpx.ConnectError`, `httpx.ReadTimeout`, `httpx.RemoteProtocolError`, an error status returned |
| `subprocess.run` | a `CompletedProcess` with a nonzero exit code, `subprocess.TimeoutExpired`, `FileNotFoundError` |

- **Keep answers out of the failures.** An answer the code is meant to act on, such as a 404 a tool reports as "not published", is not a failure: answer it in a test of its own, and keep it out of `failures`.
- **Lose the answers of calls that change something.** A post, a write, or a send can go through and still time out. Give such a call a failure with `answered=True`, and the runs show what the code does when it cannot tell whether the call went through. A call that only reads gains nothing from one.
- **Spend the retries.** Code that retries gets past a single failure. Give the call a `lasting=True` failure to reach what the code does once its retries are spent, and make the wait between retries short in the test, as through a setting, so the runs stay quick.

## Writing the promises

A promise holds on every run, whichever call failed and however. A few habits make promises catch more:

- **Compare with the run with no call failing.** What a run should leave is often easiest to say against the run with every call answered, which `cases` yields first:

  ```python
  runs = cases(reply, boundaries, before=slack.reset)
  next(runs)
  whole = slack.text()
  for case in runs:
      text = slack.text()
      if NOTE in text:
          assert text.count(NOTE) == 1
          assert whole.startswith(text.replace(NOTE, ""))
      else:
          assert text == whole
  ```

- **See every run that breaks a promise.** An assertion that fails ends the test at the first such run. pytest's `subtests` (pytest 9 or later) goes on to the others, and a pattern in them often says what is wrong:

  ```python
  def test_reply(subtests):
      for case in cases(reply, boundaries):
          with subtests.test(str(case)):
              assert not client.open_streams
  ```

- **Limit the time where a failure can leave the code waiting.** Code can wait forever for something a failed call was to bring. Put the limit in the target, as with `async with asyncio.timeout(5):`, so the test fails and names the run rather than hang.
- **Pick the promise by what the code owes.** Most promises take one of a few shapes:

  | Promise | How to check it | A bug it catches |
  |---|---|---|
  | Nothing is left open | Count what is open inside the target, and return the count | A stream closed only when it is read to the end |
  | Nothing happens twice | Count what arrived for each thing sent | A resend after an answer that was lost |
  | All or nothing | The state is what the run with no call failing left, or what was there before | The quick start's `publish` |
  | Complete, or says it is not | The result is the whole, or a part of it with one note | A failure reported as an answer |
  | Either outcome, when an answer is lost | Allow both states a call with `answered=True` can leave | A second note after a close that went through |

- **Say what each kind of failure ends in.** "The reply is complete, or it ends with a note" is kept by code that retries when it should give up, because the retry completes the reply. Say which failures are retried, and which note each one ends on.
- **Check what a run left behind while it is still running.** As `asyncio.run` ends, it closes the async generators left open and waits for the threads it started, so a stream the code never closed looks closed afterwards. Count what is open inside the target, and return the count as its result.
- **Decide from every call a run failed.** A run can fail more than one call: with `second_failures` a second one, and with a lasting failure every later call to its boundary. A promise that looks only at `case.failure` will not hold. Decide from the calls that met a failure, `case.failed_calls`, the last of which met the failure the run ended on. `case.failed("put")` gives those made to one boundary, so `if not case.failed("put"):` keeps a promise that holds only while `put` works, and `len(case.failed("put"))` counts them. A name no boundary has raises `ValueError`, so a slip in it cannot skip a check. A call that met a failure is not always one the code could not recover from, since a retry can succeed.
- **Break the code on purpose.** Put in a bug you would expect someone to make (skip a close, catch the wrong exception, give up a retry) and see a promise break. If none does, the promises need another.

## Keep the runs alike

footfault fails a call by its position: the k-th call the run with no call failing made. That is the call you mean only if every run makes the same calls in the same order up to that point. When a run does not, `cases` raises `RunsDiffer`, naming the first call that differs, rather than going on with some other call failed: a call made where another was to fail is answered. A second failure is checked the same way, against the run failing the first call.

- **Calls made from threads.** Work that async code hands to a thread through the event loop's default executor, as `asyncio.to_thread` does, runs to its end when it is handed, before anything else does, so it makes its calls in the same order every run. What it raises comes out where it is awaited. Code that needs that work to run alongside the loop, such as work that waits for the loop, can be given `real_threads=True`, and must then keep its calls in order some other way. A thread or an executor the code makes itself runs as it would, and so does a loop the target starts itself, as with `asyncio.run`: to have work handed to threads one at a time, return the coroutine from the target and let `cases` run it.
- **Calls whose number depends on timing.** How many reads of a socket a response takes depends on how its bytes arrive, so such a read makes a poor boundary. Make the response fail where it comes from instead, such as a local server that breaks it off or stops sending.
- **State that outlives a run.** A cache the first run fills makes the later ones call less. Clear it in `before`.

## How it differs

- **From a mock that scripts a failure.** A mock fails the calls a test names, one scenario per test. footfault finds the calls by running the code and fails each of them in each way you name, so a call added later to a boundary is failed too.
- **From property-based testing.** Hypothesis and tools like it vary the inputs: they generate them and shrink a failing one. footfault varies no input: it fails the calls one run of the code makes, each in each way you name and in order, so the same runs happen every time. The two go together: vary the inputs in an outer loop, and fail each call for each input.

  ```python
  for files, buffer in itertools.product([[], [IMAGE]], [0, 256]):
      for case in cases(lambda: reply(files, buffer), boundaries, before=slack.reset):
          assert not slack.open_streams
  ```
- **From fault injection on a running system.** Chaos tools break a network or a service around a deployed system, at random or on a schedule. footfault runs inside a test, on the code alone, and names the call that broke a promise.

## What it does not do

- **Two calls of the run with none failing** are not failed in the same run, unless `second_failures="all"` is given or a lasting failure goes on to the later calls to its boundary, and with `second_failures`, a call that only the second failure brings about is answered but not failed.
- **A call recovering makes in place of one the run would make anyway.** Calls are matched by their boundary, not by their arguments. When the code, after a failure, calls a boundary just as the run with none failing does at that point, with other arguments, such as posting a note where the run would post its answer, the call is taken for the run's own and is not failed as a second failure.
- **Concurrent tasks** run in the order the event loop gives them; footfault does not try other orders.
- **A running event loop.** Async targets are run on a loop of their own, so `cases` cannot be called from inside one.

## License

MIT
