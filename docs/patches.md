# Patches

A patch replaces a call to the outside world during each run, and puts it back afterwards. Give the function or the method itself, such as `Patch(subprocess.run)`: it is replaced wherever the code gets it from.

- [Choose the calls](#choose-the-calls)
- [Async code](#async-code)
- [Streams, context managers, and other calls that work later](#streams-context-managers-and-other-calls-that-work-later)
- [`NoCallToFailError`: no call that can fail was made](#nocalltofailerror-no-call-that-can-fail-was-made)
- [`InconsistentCallsError`: the runs did not make the same calls](#inconsistentcallserror-the-runs-did-not-make-the-same-calls)
- [Which call to give in special cases](#which-call-to-give-in-special-cases)
- [One run at a time](#one-run-at-a-time)

## Choose the calls

To see which outside calls the code makes, run it with no patch where that is safe: `next(run(target, []))` raises `NoCallToFailError`, which lists the files, programs, and connections it used.

| The code does | Patch |
|---|---|
| `subprocess.run(...)`, however it imports it | `Patch(subprocess.run)` |
| `client.send(...)`, with a client the test passes in | `Patch(client.send)` |
| `Client().send(...)`, with a client the code makes | `Patch(Client.send)` |
| `path.write_text(...)`, for any path | `Patch(Path.write_text)` |

`Patch(client.send)` is the method of that one client. `Patch(Client.send)` is that of every client, so `fake`, `when`, and the function of a `Failure` get the client as their first argument, as a method does.

The call is replaced in every module, class, and instance that has it as an attribute. That includes libraries: with `Patch(subprocess.run)`, a library that uses `subprocess.run` gets the replacement too. A method that a class inherits is that of the class that defines it: `Patch(Child.read)` also replaces `read` of `Parent` and of its other subclasses.

**What a patched function does itself is outside the code.** If a fake build tool writes its output with `Path.write_text`, that call is neither recorded nor failed, even where `Path.write_text` is patched. If the fake calls back a function of the code, what that function calls is recorded and failed. A helper function that a fake calls counts as one it calls back.

Give each function one patch, even if it is made for different things. The fake can look at the arguments:

```python
def programs(args, **kwargs):
    if args[0] == "pg_dump":
        ...
```

## Async code

An `async def` is replaced by an `async def`. Its `fake` can return a value or something to await.

Make the target an `async def`, or have it return the coroutine, and `run` runs it on a new asyncio event loop for each run. Write the test itself as a plain `def`, also with pytest-asyncio or AnyIO: `run` cannot start its loop where one is already running. For another loop, start it in the target: `lambda: trio.run(main)`.

Work the code hands to a thread with `asyncio.to_thread`, or to the loop's default executor, runs to its end before the loop goes on, so that the calls come in the same order in every run.

## Streams, context managers, and other calls that work later

Some calls do nothing until the code uses what they return. They fail there, as the real ones do:

| The call is | It fails | `fake` gives |
|---|---|---|
| a generator, async or not | at each item the code takes, and at the step that finds the end. Each is a call of its own: `step 0`, `step 1`, … | something to iterate over |
| a context manager made with `contextlib`, such as `httpx.stream` | as the code enters the `with` | a context manager |
| a function that returns a coroutine | where the code awaits it | a coroutine |

Taking an item is a call, so a stream of three items makes four calls. The item of a step that fails is lost. When the code closes the stream, or a failure raises from it, the answer is closed too. An answer can therefore tell whether the code closes its streams.

**A stream that ends too early**, with no error, is `Failure(StopAsyncIteration)`, or `Failure(StopIteration)` for a generator that is not async.

To break off the body of an `httpx.stream`, name the method the code reads it with: `Patch(httpx.Response.iter_lines)`.

An object of a library's own class that waits to be entered is not recognised: the call that makes it fails right away. Name a call it makes later instead, such as the client's `send`.

## `NoCallToFailError`: no call that can fail was made

In the run with nothing failing, none of the patched functions that have `failures` was called, none of them at all, or only with arguments for which no `when` holds, so there is nothing to test. Usually the code gets to another call, or keeps this one where it is not replaced:

- The code keeps the function from before the test in something other than an attribute: a list or a dict, a default argument, a `functools.partial`, or a variable of a function. Make it in the target, or give a call that it makes further in.
- The code copies or pickles the client: give the method of its class.
- The library makes a class for each object, as boto3 does for each client: give the method of the client the code uses, or `botocore.client.BaseClient._make_api_call`, which all of them go through.
- The call is made in another process: only this one has the replacement. Fail the call that starts the work.

## `InconsistentCallsError`: the runs did not make the same calls

footfault fails a call by its place in the order: the third call of the first run. Every run must therefore make the same calls up to there, and when one does not, `run` says which call differs rather than fail another. What usually makes them differ:

- **Something is left over from an earlier run**, such as a cache or a file. Put it back with `reset`.
- **Threads take turns as they like.** Calls from threads are replaced, counted, and failed like any other, but the threads must make them in the same order in every run, as when one is waited for before the next. For async code, hand the work to `asyncio.to_thread` and let `run` run the coroutine. For a `ThreadPoolExecutor`, have the test give the code one with `max_workers=1`.
- **The number of calls depends on timing**, such as how many reads it takes to receive a response. Name a call further out, or have a local server break off the response.
- **The order is random**, as with `random.shuffle`, or work sorted by a new ID.

Calls are compared by the function called, not by arguments.

## Which call to give in special cases

- **A method of a frozen dataclass or a pydantic model**: give that of its class.
- **A method of a class written in C**, such as `sqlite3.Connection`: have the code use a subclass, and give the method of that. `sqlite3.connect` takes one as `factory`.
- **The `__new__` a class has from `object`**: give its `__init__`.
- **A call the class makes anew each time**, as with `functools.singledispatchmethod`: give what makes it, `vars(Client)["send"]`. A property that gives the call is given as `Client.send`, and is then read when the code reads it.
- **One function under several names**, as when each method of a fake is the same `lambda`: that is one call. Give each name a function of its own.

## One run at a time

`run` replaces calls for the whole process, so only one run can go on at a time; another raises `RuntimeError`. Tests that run in parallel must be in separate processes, as with pytest-xdist.
