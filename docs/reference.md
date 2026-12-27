# Reference

Everything here is imported from `footfault`.

## `run(target, patches, *, reset=(), before=…)`

Runs `target` again and again, and yields a [`Result`](#result) after each time.

| Argument | |
|---|---|
| `target` | A function of no arguments that runs the code under test. A coroutine it returns is run on a new asyncio event loop. |
| `patches` | The outside calls to answer and fail. The same call twice raises `ValueError`. |
| `reset` | A list of what a run changes, such as a fake. Each is put back as it was when `run` was called, [ahead of every run](#what-each-run-starts-from). |
| `before` | A function called ahead of each run, once `reset` is put back, for anything else, such as a cache to clear. Nothing is patched yet, so its calls are real, and are not counted. |

**Order of the runs.** First the one with nothing failing. Then, for each call it made and each failure of that call's patch, a run failing that one. After those come the runs that fail several calls: what the code did about a failure, and every call to one patched function. The runs and their order are the same every time.

**What the code does about a failure** is failed as well:

- **A call it tries again** fails on every try in one more run, until the code gives up. After 100 tries the next is let through, as code that never gives up would not end. `str(result)` says so, and so does `pytest -v`. If the code does give up, but later than that, lower its number of tries in the test.
- **Any other call**, such as a clean-up or a note about the failure, is failed in each way it can fail, when the run took the code down a path that no run before it had. When it did not, the call is failed only in the first way of its patch's `failures` that can fail it, and in the others if that opens a new path. A run that fails two calls or more and took no new path has none of these calls failed.

What the code does about those failures is failed in turn, until no run takes a new path. A path is told by the lines, branches, and exceptions the run went through in the code under test and its tests. [Libraries](#what-is-a-library) are not followed: for code that is installed as one, the first run to call a patched function is what counts.

**Every call to one patched function** fails in one more run, from the first call after which the code goes on to others when it fails. This is a service that is down, such as when no search of several gives anything. A call before it, which the code cannot do without, succeeds, as nothing after it would be reached otherwise. They fail in the way that fails the most of them, the first listed of several, and in the others if that opens a new path. `str(result)` says `and every one after it`. Of code that never gives up, the call after 100 for each that the run with nothing failing made is let through.

**What can be missed:**

- **Several patched functions failing at once**, each on its own account, such as a store and a queue that are both down.
- **Some calls to a patched function failing and others not**, when it takes more than one, such as two searches of three. So too where a call the code cannot do without comes between or after those it can: the run ends there.
- **A path that takes one kind of failure and some state.** Code can treat one kind of failure apart, and only in some state, such as closing a stream it has opened when the note fails with a timeout. If no path is new before that and the first of the `failures` does not open it either, no run gets there. The same goes for every call failing at once. So list the failure that matters most first.

**Which calls those are.** The calls made after the failure are matched with those that the run without it made after the same point. What is left over was brought about by the failure. Calls are alike when they are to the same function and made from the same lines of the code, whatever their arguments. The calls of the task that met the failure are matched in order, and those of other tasks by their number. Where more calls are alike than were expected, as with a retry in a loop, the earlier ones are the added ones. A call left over is another try when it is like the one that failed. From then on, the tries are the calls like it that also have the arguments the first two had in common. Where the first two had the same arguments throughout, any call to the patch with those is a try, from whatever line, as the last one after a loop is. A call with no arguments is a try only from the same lines.

**It raises:**

| | |
|---|---|
| what `target` raises | with notes that name the run and tell what happened in it. The runs end there. |
| `NoCallToFailError` | The run with nothing failing made no call that can fail. [What to do](patches.md#nocalltofailerror-no-call-that-can-fail-was-made) |
| `InconsistentCallsError` | A run made other calls before the one it was to fail. [What to do](patches.md#inconsistentcallserror-the-runs-did-not-make-the-same-calls) |
| `TypeError` | A `fake` does not take the arguments of a call, `before` is an `async def`, or `reset` is given what cannot be put back. |
| what `when` raises | as when it cannot take the arguments. Like the `TypeError` above, it is raised even if the code under test caught it. |
| `RuntimeError` | Another run is going on in the process, or other tools have taken every place that [`sys.monitoring`](https://docs.python.org/3/library/sys.monitoring.html) has. |

A call to `run` that is never looped over runs nothing, and gives a `RuntimeWarning`.

### What is a library

Python's own files, and those in a folder named `site-packages` or `dist-packages`, in any environment. The rest is the code under test and its tests, which includes:

- **what is installed as editable**, as with `pip install -e` or `uv sync` in a project: its files stay where they are. The project under test is often installed so. Another library installed so is followed too, which makes more runs.
- **what is copied elsewhere**, as with `pip install --target vendor`.

### What each run starts from

```python
for result in run(target, patches, reset=[slack, bucket], before=lookup.cache_clear):
    ...
```

`reset` puts back the items of a list, dict, set, deque, or bytearray, and the attributes of any other object. The same goes for what those hold in turn, such as a list in an attribute, or a fake in a fake. Every object stays the one it is, so the code sees the change through its own references.

- **Make the fake in the test**, and call `run` before anything changes it. A fake that several tests share is put back as the test before left it. So is a cache that the code keeps for the life of the process: empty it in `before` instead.
- **Clients, loggers, and other objects of a library's classes** stay as they are, and so do those of most of Python's own classes. Give such an object itself to have it put back.
- **An iterator or an open file** cannot go back to where it was, and raises `TypeError`. In the fake, keep a list and a position in it instead of `iter([...])`.
- **What a result holds of a fake is put back too.** If `target` returns `slack.posts`, copy it: `list(slack.posts)`.

## `check(results, *assertions)`

Checks several assertions on the same runs. `results` is what [`run`](#runtarget-patches--reset-before) gives, and each assertion is a function that takes a [`Result`](#result), asserts what must hold, and returns nothing:

```python
def nothing_is_left_open(result):
    assert not slack.open_streams


check(run(target, patches, reset=[slack]), nothing_is_left_open)
```

After each run, every assertion is called with it, in the order given. An assertion that breaks does not stop the others, or the later runs. When every assertion held in every run it was checked on, it returns the number of runs.

**A run counts for an assertion** when it got to an `assert` in it. What the assertion says nothing about is left out with `if`:

```python
def a_refusal_is_not_retried(result):
    if REFUSED in result.failures():
        assert len(result.calls(to=slack.send)) == 1
```

These count as one:

- **an `assert`** in the assertion, or in a function made in it
- **a call from the assertion to a function whose name starts with `assert`**, such as `assertEqual` of unittest, or to `pytest.raises` or `pytest.warns`
- **either of these in what the assertion calls**, when it has no `assert` of its own. An `assert` in a library does not count. When the assertion has its own, those of its helpers do not count, as they can be about something else on the way there.

`pytest.fail` breaks an assertion, but a run in which it is not called does not count.

**Every `assert` written in the assertion must be got to** in some run. One that is not is told by its line, even when the assertion got to others:

```text
not checked: a press that shows no error signs the person in, as no run got to the `assert` at line 268
```

Those in the functions it calls are not looked at one by one.

**It raises:**

| | |
|---|---|
| `AssertionError` | An assertion broke, or was not checked: no run got to an `assert` in it, or to one of its own `assert`s. It lists every assertion: `ok`, `broken`, or `not checked`, with the number of runs. For a broken one it adds the text of `result.explain()` for the first run that broke it, what that run logged, the line of the `assert`, and its message. An assertion is named by its function, with spaces for the underscores. |
| `TypeError` | No assertion is given, one is not a function, or one returned something, as `return a == b` does in place of `assert a == b`. |
| what an assertion raises | when that comes from anything but an `assert`, `pytest.fail`, or a `pytest.raises` in which nothing was raised, each of which breaks the assertion. The runs end there. |

It also raises what `run` raises. That, and what an assertion raises other than from an `assert`, carries a note of the assertions broken in the runs before it.

## `Patch(function, *, fake=None, failures=())`

An outside call to replace. See [Patches](patches.md).

| Argument | |
|---|---|
| `function` | The function or the method itself, such as `subprocess.run` or `client.send`. |
| `fake` | A function called in place of `function`, with the same arguments, when the call is not to fail. The call returns what it returns. Without it, `function` itself is called. |
| `failures` | The ways the call fails. A patch without any is only answered and recorded, and if none has any, only the run with nothing failing is made. |

## `Failure(effect, *, label=None, when=None)`

One way a call fails. `effect` is what comes of the call then:

| `effect` | |
|---|---|
| an exception, or the class of one | The call raises it. |
| a function | It runs in place of the call, with its arguments. What it returns or raises is what the code gets. For an async call or a stream it can be an `async def`. |
| anything else | The call returns it. For a stream, it is an item in place of the one that was to come, or one more at its end. |

- **`label`**: how the failure is named in what is printed. Without it, that is the `repr` of the exception or of the value, or the name of the function.
- **`when`**: called with the arguments of each call, as the call is made. A call it does not hold for has no run failing it this way.

To see which failure a run had, keep it in a name: `TIMED_OUT in result.failures()`.

## `Result`

What came of one run.

| | |
|---|---|
| `return_value` | What `target` returned. |
| `calls(*, to=None)` | A list of the calls the run made to patched functions, in order, those that failed included. With `to`, only those to that function or method, given as itself or as its `Patch`: `len(result.calls(to=bucket.put))` counts the attempts, and `not result.calls(to=bucket.put)` says there were none. Each step of a stream is one. One that is not patched raises `ValueError`. |
| `failed_calls(*, to=None)` | A list of those of `calls` that failed, in order: later tries and what the code did about a failure too. `to` is as for `calls`. |
| `failures(*, to=None)` | A list of how each of `failed_calls` failed, in the same order: `REFUSED in result.failures()`. One that two calls met is in it twice. `to` is as for `calls`. |
| `str(result)` | One line: which calls failed, and how. |
| `result.explain()` | A few lines: that, where the call was made, what was called after it, and `return_value`. For the run with nothing failing, every call it made, the patched functions it did not call, and [what else it used outside the process](#calls-that-are-not-patched). |

### Calls that are not patched

In the run with nothing failing, footfault notes what the code opens, changes, starts, or connects to, and lists what no patch covers: files and directories, programs, sockets, and SQLite databases. Each line of code is listed once for each function it calls.

- The name is that of the function your code calls, such as `subprocess.run` or `Path.write_text`. [Patch it](patches.md#choose-the-calls): `Patch(Path.write_text)`.
- Python reports these calls to [audit hooks](https://docs.python.org/3/library/audit_events.html). A library written in C may not report its own.
- Left out are what a patched function itself does, imports, what coverage.py does to measure, and files read from Python, a library, or the system, such as certificates and time zones.

## `Call`

One call of a run.

| | |
|---|---|
| `function` | The function or the method that was called, as given to `Patch`: `call.function == bucket.put`. |
| `args`, `kwargs` | The arguments, as `fake` got them. They are the objects themselves, so a list the code changes later is seen changed. For a step of a stream, they are those the stream was made with. |
| `failure` | The failure it met, or `None`. |

## With pytest

footfault comes with a plugin that needs no setup. When a test fails while it looks at a run, in the loop or after leaving it, the text of `result.explain()` is added to the error. If the assertion's message is the result, as in `assert ok, result`, the first line is not repeated.

With `-v`, pytest ends with a line for each passing test that looked at runs: how many runs there were, how many of them failed a call to each patched function, and the first calls that are not patched. A call that was let through after 100 tries is told under it. With `-vv`, each assertion the test gave to `check` follows, with how many runs it was checked on.

A result taken out of a list is not known to be looked at. Give it as the message: `assert not broken, broken[0].explain()`.
