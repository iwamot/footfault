# footfault

Run your code once for each way one of its outside calls can fail, and check what it still promises.

Code that talks to the outside world (a subprocess, an HTTP API, a chat service) has a failure path behind every call it makes, and tests usually walk only a few of them. footfault walks all of them, one at a time. It runs the code once with every outside call answered, records the calls it made, then runs it again once for each of those calls and each way that call can fail, failing only that call. Your test then checks what the code promises on every run, such as "it does not raise", "it leaves nothing open", or "the result is either complete or says it failed", rather than which calls were made in which order.

## Install

```sh
pip install footfault
```

footfault depends on nothing outside the standard library and works with any test runner.

## Usage

Name each outside call as a `Boundary`: the object that holds it, its name, how it answers when it does not fail, and the ways it can fail. `cases` runs the code under test with those calls replaced and yields one `Case` per run, the run with no call failing first.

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
        assert case.result.exit_code in (0, 2), case
```

- **`raises(make)`**: the call raises the exception `make` builds.
- **`returns(label, make)`**: the call returns what `make` builds, for failures a call reports in what it returns, such as an exit code or an error response.
- **`before`**: a function `cases` calls ahead of every run, to forget what an earlier run left behind, such as a cache.

Each `Case` holds the calls the run made (`calls`), the position and failure of the call it failed (`failed_at`, `failure`, `failed_call`), and what the code returned (`result`). Its `str` names the failing call, such as `call #2 to subprocess.run failing with exit 1`, so passing the case as an assertion's message tells you which run broke a promise. An exception that escapes the code under test gets the same text as a note. A run that ends before it makes the call it was to fail has no `failed_call`, and its `str` says so.

`cases` yields each run as soon as it ends, so a test can check state the run left behind, such as an open connection or a file, before the next run starts.

### Calls a failure brings about

A failure can make the code do more: retry, send again, or post a note saying the call failed. Those calls are answered, but not failed, unless `cases` is given `second_failures=True`. Then each run failing one call is followed by runs that also fail, in each way it can fail, each call that first failure brought about. A call is brought about by the failure when it is left over once the calls after the failure are matched, in order and from the end, with the calls the run with no call failing made after the same point.

```python
for case in cases(reply, boundaries, second_failures=True):
    assert not client.open_streams, case
```

Such a case also holds the second call it failed (`then_at`, `then_failure`, `then_call`), and its `str` names both, such as `call #2 to subprocess.run failing with exit 1, then call #3 to subprocess.run failing with exit 1`.

### Async code

A boundary that is an `async def` gets a stand-in that is one too, and its answer may be a plain value or an awaitable. A target that returns a coroutine is run on a new event loop, so `cases` is called from a test that is not itself async.

```python
async def reply() -> None:
    await bot.reply(client, event)


for case in cases(reply, boundaries):
    assert not client.open_streams, case
```

A boundary that is an async generator function is a stream: its answer gives an async iterable, and each item taken from it counts as a call that can fail, as does the step that finds the stream has ended. When the stream is closed, or a failure raises from it, the answer is closed too, so an answer can check that the code under test closes what it opens.

### Where boundaries can live

The owner of a boundary can be a module, a class, or an instance, and footfault puts back what it replaced when each run ends. Name the owner the code under test looks the call up on: a function imported with `from module import name` is looked up on the importing module, not on `module`.

To answer calls with state, such as a chat service that remembers which messages are open, write a fake that keeps the state, and make its methods the boundaries. A fake that subclasses the real client keeps the type checker satisfied and leaves the client's own logic between the calls running for real.

## What it does not do

- **Two calls of the run with none failing** are not failed in the same run, and with `second_failures`, a call that only the second failure brings about is answered but not failed.
- **Concurrent tasks** run in the order the event loop gives them; footfault does not try other orders.
- **A running event loop.** Async targets are run on a loop of their own, so `cases` cannot be called from inside one.

## License

MIT
