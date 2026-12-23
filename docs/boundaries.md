# Boundaries

A boundary names an outside call by where the code looks it up: `Boundary(owner, name)` replaces `owner.name` during each run and puts it back afterwards.

- [Choose the owner](#choose-the-owner)
- [Async code](#async-code)
- [Streams, context managers, and other calls that work later](#streams-context-managers-and-other-calls-that-work-later)
- [`NoBoundaryCalled`: the call was not replaced](#noboundarycalled-the-call-was-not-replaced)
- [`RunsDiffer`: the runs did not make the same calls](#runsdiffer-the-runs-did-not-make-the-same-calls)
- [Owners that cannot be used](#owners-that-cannot-be-used)
- [One run at a time](#one-run-at-a-time)

## Choose the owner

To see which outside calls the code makes, run it with no boundary where that is safe: `next(cases(target, []))` raises `NoBoundaryCalled`, which lists the files, programs, and connections it used.

The owner is the module, class, or instance through which the code reaches the call:

| The code does | Boundary |
|---|---|
| `import subprocess` … `subprocess.run(...)` | `Boundary(subprocess, "run")` |
| `from subprocess import run` … `run(...)` in `app.py` | `Boundary(app, "run")` |
| `client.send(...)`, with a client the test passes in | `Boundary(client, "send")` |
| `Client().send(...)`, with a client the code makes | `Boundary(Client, "send")` |
| `path.write_text(...)`, for any path | `Boundary(Path, "write_text")` |

With a class as the owner, `answer`, `when`, and the function of a `Failure` get the instance as their first argument, as a method does. With an instance, they do not.

Give each call one boundary, even if it is made for different things. The answer can look at the arguments:

```python
def programs(args, **kwargs):
    if args[0] == "pg_dump":
        ...
```

## Async code

An `async def` is replaced by an `async def`. Its `answer` can return a value or something to await.

Make the target an `async def`, or have it return the coroutine, and `cases` runs it on a new asyncio event loop for each run. Write the test itself as a plain `def`, also with pytest-asyncio or AnyIO: `cases` cannot start its loop where one is already running. For another loop, start it in the target: `lambda: trio.run(main)`.

Work the code hands to a thread with `asyncio.to_thread`, or to the loop's default executor, runs to its end before the loop goes on, so that the calls come in the same order in every run. If that work waits for the loop, it would wait forever: give `real_threads=True`.

## Streams, context managers, and other calls that work later

Some calls do nothing until the code uses what they return. They fail there, as the real ones do:

| `owner.name` is | It fails | `answer` gives |
|---|---|---|
| a generator, async or not | at each item the code takes, and at the step that finds the end. Each is a call of its own: `step 0`, `step 1`, … | something to iterate over |
| a context manager made with `contextlib`, such as `httpx.stream` | as the code enters the `with` | a context manager |
| a function that returns a coroutine | where the code awaits it | a coroutine |

Taking an item is a call, so a stream of three items makes four calls. The item of a step that fails is lost, with or without `answered=True`. When the code closes the stream, or a failure raises from it, the answer is closed too. An answer can therefore tell whether the code closes its streams.

**A stream that ends too early**, with no error, is `raises(StopAsyncIteration)`, or `raises(StopIteration)` for a generator that is not async.

To break off the body of an `httpx.stream`, name the method the code reads it with: `Boundary(httpx.Response, "iter_lines")`.

An object of a library's own class that waits to be entered is not recognised: the call that makes it fails right away. Name a call it makes later instead, such as the client's `send`.

## `NoBoundaryCalled`: the call was not replaced

In the run with nothing failing, none of the boundaries with `failures` was called, or none of the boundaries at all, so there is nothing to test. Usually the code looks the call up somewhere else:

- The code has `from module import name`: the owner is the module that imports it.
- The code keeps the call or the client from before the test, such as in a cache or a default argument. Clear it in `before`, or name the class.
- The code copies or pickles the client: name its class.
- The library makes a class for each object, as boto3 does for each client: name the client the code uses, or `botocore.client.BaseClient._make_api_call`, which all of them go through.
- The call is made in another process: only this one has the replacement. Fail the call that starts the work.

## `RunsDiffer`: the runs did not make the same calls

footfault fails a call by its place in the order: the third call of the first run. Every run must therefore make the same calls up to there, and when one does not, `cases` says which call differs rather than fail another. What usually makes them differ:

- **Something is left over from an earlier run**, such as a cache or a file. Reset it in `before`.
- **Threads take turns as they like.** Calls from threads are replaced, counted, and failed like any other, but the threads must make them in the same order in every run, as when one is waited for before the next. For async code, hand the work to `asyncio.to_thread` and let `cases` run the coroutine. For a `ThreadPoolExecutor`, have the test give the code one with `max_workers=1`.
- **The number of calls depends on timing**, such as how many reads it takes to receive a response. Name a call further out, or have a local server break off the response.
- **The order is random**, as with `random.shuffle`, or work sorted by a new ID.

Calls are compared by boundary, not by arguments.

## Owners that cannot be used

- **An instance that cannot be changed**, such as a frozen dataclass or a pydantic model: name its class.
- **A class written in C**, such as `sqlite3.Connection`: have the code use a subclass, and name that. `sqlite3.connect` takes one as `factory`.
- **The `__new__` a class has from `object`**: name `__init__`.
- **A property that gives the call** is read before the run when the owner is an instance. Name the class to have it read when the code does.

## One run at a time

`cases` replaces calls for the whole process, so only one run can go on at a time; another raises `RuntimeError`. Tests that run in parallel must be in separate processes, as with pytest-xdist.
