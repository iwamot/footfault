# Patches

A patch replaces a call to the outside world during each run, and puts it back afterwards. Give the function or the method itself: `Patch(subprocess.run)`. It is replaced wherever the code gets it from.

- [Choose the calls](#choose-the-calls)
- [Async code and threads](#async-code-and-threads)
- [Streams and context managers](#streams-and-context-managers)
- [`NoCallToFailError`: no call that can fail was made](#nocalltofailerror-no-call-that-can-fail-was-made)
- [`InconsistentCallsError`: the runs did not make the same calls](#inconsistentcallserror-the-runs-did-not-make-the-same-calls)
- [Special cases](#special-cases)
- [One run at a time](#one-run-at-a-time)

## Choose the calls

| The code does | Patch |
|---|---|
| `subprocess.run(...)`, however it imports it | `Patch(subprocess.run)` |
| `client.send(...)`, with a client the test passes in | `Patch(client.send)` |
| `Client().send(...)`, with a client the code makes | `Patch(Client.send)` |
| `path.write_text(...)`, for any path | `Patch(Path.write_text)` |

With `Patch(Client.send)`, `fake` and `when` get the client as their first argument, as a method does.

**Not sure what the code calls?** Where it is safe to run for real, `next(run(target, []))` stops with an error that lists the files, programs, and connections it used.

**One function used for several things** gets one patch. Its `fake` can look at the arguments:

```python
def programs(args, **kwargs):
    if args[0] == "pg_dump":
        ...
```

**Libraries get the replacement too.** With `Patch(subprocess.run)`, so does a library that uses `subprocess.run`.

**What a `fake` itself calls is not counted**, as it is no part of the code under test.

## Async code and threads

Patch an `async def` like any other function. Its `fake` can be a plain function or an `async def`.

`run` runs an `async def` target on a new event loop each time, so write the test itself as a plain `def`, also with pytest-asyncio or AnyIO. For another loop, start it in the target: `run(trio.run, args=[main], patches=patches)`.

Calls from threads are replaced and failed too. The threads must make them in the same order in every run:

- With `asyncio.to_thread`, they do.
- With a `ThreadPoolExecutor`, have the test give the code one with `max_workers=1`.

## Streams and context managers

These fail where the real ones do:

| The call gives | It fails | `fake` gives |
|---|---|---|
| a stream (a generator, async or not) | at each item the code takes, and at the end | something to iterate over |
| a context manager made with `contextlib`, such as `httpx.stream` | as the code enters the `with` | a context manager |

Each item taken from a stream is a call of its own, shown as `step 0`, `step 1`, and so on.

- **A stream that ends too early**, with no error, is `Failure(StopAsyncIteration)`, or `Failure(StopIteration)` if it is not async.
- **To break off the body of an `httpx.stream`**, patch the method the code reads it with: `Patch(httpx.Response.iter_lines)`.
- **A library's own object that is entered later** fails as it is made. To fail it later, patch a call it makes then, such as the client's `send`.

## `NoCallToFailError`: no call that can fail was made

The run with nothing failing called none of the patched functions that have `failures`, or no `when` was true. The message lists what the code called instead. The usual causes:

| Cause | What to do |
|---|---|
| The code took the function before the test, and keeps it in a list, a dict, a default argument, or a `functools.partial` | Make that in [a function given as `args` or `kwargs`](reference.md#what-the-target-is-called-with), or patch a call made further in |
| The code copies or pickles the client | Patch the method of its class |
| The library makes a class for each client, as boto3 does | Patch the method of the client the code uses, or `botocore.client.BaseClient._make_api_call` |
| The call is made in another process | Patch the call that starts the process |

## `InconsistentCallsError`: the runs did not make the same calls

footfault picks a call to fail by its place in the order, so every run has to make the same calls up to there. The message says which one differs. The usual causes:

| Cause | What to do |
|---|---|
| A cache or a file is left over from an earlier run | Put it back with [`reset`](reference.md#what-each-run-starts-from) |
| Threads take turns as they like | [Have them run in order](#async-code-and-threads) |
| The number of calls depends on timing, such as reads from a socket | Patch a call further out |
| The order is random, as with `random.shuffle` or new IDs | Fix the seed or the IDs in the test |

## Special cases

| To patch | Give |
|---|---|
| a method of a frozen dataclass or a pydantic model | that of its class |
| a method of a class written in C, such as `sqlite3.Connection` | that of a subclass, which the code uses: `sqlite3.connect` takes one as `factory` |
| the `__new__` a class has from `object` | its `__init__` |
| a `functools.singledispatchmethod` | `vars(Client)["send"]` |
| methods of a fake that are all the same `lambda` | a function of its own for each |

## One run at a time

`run` replaces calls for the whole process, so a second one at the same time raises `RuntimeError`. To run tests in parallel, use separate processes, as pytest-xdist does.
