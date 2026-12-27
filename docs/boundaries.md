# Boundaries

A boundary is a call to the outside world. Give the function or the method itself, such as `Boundary(subprocess.run)`: footfault replaces it during each run, wherever the code gets it from, and puts it back afterwards.

- [Choose the calls](#choose-the-calls)
- [Async code](#async-code)
- [Streams, context managers, and other calls that work later](#streams-context-managers-and-other-calls-that-work-later)
- [`NoBoundaryCalled`: the call was not replaced](#noboundarycalled-the-call-was-not-replaced)
- [`RunsDiffer`: the runs did not make the same calls](#runsdiffer-the-runs-did-not-make-the-same-calls)
- [Calls that cannot be replaced](#calls-that-cannot-be-replaced)
- [One run at a time](#one-run-at-a-time)

## Choose the calls

To see which outside calls the code makes, run it with no boundary where that is safe: `next(cases(target, []))` raises `NoBoundaryCalled`, which lists the files, programs, and connections it used.

| The code does | Boundary |
|---|---|
| `subprocess.run(...)`, however it imports it | `Boundary(subprocess.run)` |
| `client.send(...)`, with a client the test passes in | `Boundary(client.send)` |
| `Client().send(...)`, with a client the code makes | `Boundary(Client.send)` |
| `path.write_text(...)`, for any path | `Boundary(Path.write_text)` |

`Boundary(client.send)` is the method of that one client. `Boundary(Client.send)` is that of every client, so `answer`, `when`, and the function of a `Failure` get the client as their first argument, as a method does.

The call is replaced in every module, class, and instance that has it as an attribute. That includes libraries: with `Boundary(subprocess.run)`, a library that uses `subprocess.run` gets the replacement too. A method that a class inherits is that of the class that defines it: `Boundary(Child.read)` also replaces `read` of `Parent` and of its other subclasses.

**What a boundary does itself is outside the code.** If a fake build tool writes its output with `Path.write_text`, that call is neither recorded nor failed, even where `Path.write_text` is a boundary. If the fake calls back a function of the code, what that function calls is recorded and failed. A helper function that a fake calls counts as one it calls back.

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

| The call is | It fails | `answer` gives |
|---|---|---|
| a generator, async or not | at each item the code takes, and at the step that finds the end. Each is a call of its own: `step 0`, `step 1`, … | something to iterate over |
| a context manager made with `contextlib`, such as `httpx.stream` | as the code enters the `with` | a context manager |
| a function that returns a coroutine | where the code awaits it | a coroutine |

Taking an item is a call, so a stream of three items makes four calls. The item of a step that fails is lost. When the code closes the stream, or a failure raises from it, the answer is closed too. An answer can therefore tell whether the code closes its streams.

**A stream that ends too early**, with no error, is `raises(StopAsyncIteration)`, or `raises(StopIteration)` for a generator that is not async.

To break off the body of an `httpx.stream`, name the method the code reads it with: `Boundary(httpx.Response.iter_lines)`.

An object of a library's own class that waits to be entered is not recognised: the call that makes it fails right away. Name a call it makes later instead, such as the client's `send`.

## `NoBoundaryCalled`: the call was not replaced

In the run with nothing failing, none of the boundaries with `failures` was called, or none of the boundaries at all, so there is nothing to test. Usually the code gets to another call, or keeps this one where it is not replaced:

- The code keeps the function from before the test in something other than an attribute: a list or a dict, a default argument, a `functools.partial`, or a variable of a function. Make it in the target, or give a call that it makes further in.
- The code copies or pickles the client: give the method of its class.
- The library makes a class for each object, as boto3 does for each client: give the method of the client the code uses, or `botocore.client.BaseClient._make_api_call`, which all of them go through.
- The call is made in another process: only this one has the replacement. Fail the call that starts the work.

## `RunsDiffer`: the runs did not make the same calls

footfault fails a call by its place in the order: the third call of the first run. Every run must therefore make the same calls up to there, and when one does not, `cases` says which call differs rather than fail another. What usually makes them differ:

- **Something is left over from an earlier run**, such as a cache or a file. Reset it in `before`.
- **Threads take turns as they like.** Calls from threads are replaced, counted, and failed like any other, but the threads must make them in the same order in every run, as when one is waited for before the next. For async code, hand the work to `asyncio.to_thread` and let `cases` run the coroutine. For a `ThreadPoolExecutor`, have the test give the code one with `max_workers=1`.
- **The number of calls depends on timing**, such as how many reads it takes to receive a response. Name a call further out, or have a local server break off the response.
- **The order is random**, as with `random.shuffle`, or work sorted by a new ID.

Calls are compared by boundary, not by arguments.

## Calls that cannot be replaced

- **A method of an instance that cannot be changed**, such as a frozen dataclass or a pydantic model: give that of its class.
- **A method of a class written in C**, such as `sqlite3.Connection`: have the code use a subclass, and give the method of that. `sqlite3.connect` takes one as `factory`.
- **The `__new__` a class has from `object`**: give its `__init__`.
- **A call the class makes anew each time**, as with `functools.singledispatchmethod`: give what makes it, `vars(Client)["send"]`. A property that gives the call is given as `Client.send`, and is then read when the code reads it.
- **One function under several names**, as when each method of a fake is the same `lambda`: that is one call. Give each name a function of its own.

## One run at a time

`cases` replaces calls for the whole process, so only one run can go on at a time; another raises `RuntimeError`. Tests that run in parallel must be in separate processes, as with pytest-xdist.
