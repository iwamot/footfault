# Reference

Everything here is imported from `footfault`.

## `cases(target, boundaries, *, before=…, real_threads=False)`

Yields a [`Case`](#case) after each run of `target`.

| Argument | |
|---|---|
| `target` | A function of no arguments that runs the code under test. A coroutine it returns is run on a new asyncio event loop. |
| `boundaries` | The outside calls to answer and fail. The same call twice raises `ValueError`. |
| `before` | A plain function called ahead of each run, to put back what the last one changed. [`restores`](#restoresthing-more) makes one for fakes. The boundaries are not replaced yet, so its calls are real, and are not counted. |
| `real_threads` | Let work that async code hands to a thread run alongside the event loop. |

**Order of the runs.** First the one with nothing failing. Then, for each call it made and each failure of that call's boundary, a run failing that one. After those come the runs that fail several calls: what the code did about a failure, and every call to one boundary. The runs and their order are the same every time.

**What the code does about a failure** is failed as well:

- **A call it tries again** fails on every try in one more run, until the code gives up. After 100 tries the next is let through, as code that never gives up would not end. `str(case)` says so, and so does `pytest -v`. If the code does give up, but later than that, lower its number of tries in the test.
- **Any other call**, such as a clean-up or a note about the failure, is failed in each way it can fail, when the run took the code down a path that no run before it had. When it did not, the call is failed only in the first way of its boundary's `failures` that can fail it, and in the others if that opens a new path. A run that fails two calls or more and took no new path has none of these calls failed.

What the code does about those failures is failed in turn, until no run takes a new path. A path is told by the lines, branches, and exceptions the run went through in the code under test and its tests. [Libraries](#what-is-a-library) are not followed: for code that is installed as one, the first run to call a boundary is what counts.

**Every call to one boundary** fails in one more run, from the first call after which the code goes on to others when it fails. This is a service that is down, such as when no search of several gives anything. A call before it, which the code cannot do without, succeeds, as nothing after it would be reached otherwise. They fail in the way that fails the most of them, the first listed of several, and in the others if that opens a new path. `str(case)` says `and every one after it`. Of code that never gives up, the call after 100 for each that the run with nothing failing made is let through.

**What can be missed:**

- **Several boundaries failing at once**, each on its own account, such as a store and a queue that are both down.
- **Some calls to a boundary failing and others not**, when it takes more than one, such as two searches of three. So too where a call the code cannot do without comes between or after those it can: the run ends there.
- **A path that takes one kind of failure and some state.** Code can treat one kind of failure apart, and only in some state, such as closing a stream it has opened when the note fails with a timeout. If no path is new before that and the first of the `failures` does not open it either, no run gets there. The same goes for every call failing at once. So list the failure that matters most first.

**Which calls those are.** The calls made after the failure are matched with those that the run without it made after the same point. What is left over was brought about by the failure. Calls are alike when they are to the same boundary and made from the same lines of the code, whatever their arguments. The calls of the task that met the failure are matched in order, and those of other tasks by their number. Where more calls are alike than were expected, as with a retry in a loop, the earlier ones are the added ones. A call left over is another try when it is like the one that failed. From then on, the tries are the calls like it that also have the arguments the first two had in common. Where the first two had the same arguments throughout, any call to the boundary with those is a try, from whatever line, as the last one after a loop is. A call with no arguments is a try only from the same lines.

**It raises:**

| | |
|---|---|
| what `target` raises | with notes that name the run and tell what happened in it. The runs end there. |
| `NoBoundaryCalled` | The run with nothing failing made no call that can fail. [What to do](boundaries.md#noboundarycalled-the-call-was-not-replaced) |
| `RunsDiffer` | A run made other calls before the one it was to fail. [What to do](boundaries.md#runsdiffer-the-runs-did-not-make-the-same-calls) |
| `TypeError` | An `answer` does not take the arguments of a call, or `before` is an `async def`. |
| what `make` or `when` raises | when what `returns` is to give cannot be built, or `when` cannot take the arguments. Like the `TypeError` above, it is raised even if the code under test caught it. |
| `RuntimeError` | Another run is going on in the process, or other tools have taken every place that [`sys.monitoring`](https://docs.python.org/3/library/sys.monitoring.html) has. |

A call to `cases` that is never looped over runs nothing, and gives a `RuntimeWarning`.

### What is a library

Python's own files, and those in a folder named `site-packages` or `dist-packages`, in any environment. The rest is the code under test and its tests, which includes:

- **what is installed as editable**, as with `pip install -e` or `uv sync` in a project: its files stay where they are. The project under test is often installed so. Another library installed so is followed too, which makes more runs.
- **what is copied elsewhere**, as with `pip install --target vendor`.

## `check(runs, *promises)`

Checks several promises on the same runs. `runs` is what [`cases`](#casestarget-boundaries--before-real_threadsfalse) gives, and each promise is a function that takes a [`Case`](#case), asserts what must hold, and returns nothing:

```python
def nothing_is_left_open(case):
    assert not slack.open_streams


check(cases(target, boundaries, before=restores(slack)), nothing_is_left_open)
```

After each run, every promise is called with its case, in the order given. A promise that breaks does not stop the others, or the later runs. When every promise held in every run it was checked on, it returns the number of runs.

**A run counts for a promise** when it got to an assertion in it. What the promise says nothing about is left out with `if`:

```python
def a_refusal_is_not_retried(case):
    if case.failure is REFUSED:
        assert len(case.calls_to("send")) == 1
```

These are assertions:

- **an `assert`** in the promise, or in a function made in it
- **a call from the promise to a function whose name starts with `assert`**, such as `assertEqual` of unittest, or to `pytest.raises` or `pytest.warns`
- **either of these in what the promise calls**, when it has no `assert` of its own. An `assert` in a library does not count. When the promise has its own, those of its helpers do not count, as they can be about something else on the way there.

`pytest.fail` breaks a promise, but a run in which it is not called does not count.

**Every `assert` written in the promise must be got to** in some run. One that is not is told by its line, even when the promise got to others:

```text
not checked: a press that shows no error signs the person in, as no run got to the `assert` at line 268
```

Those in the functions it calls are not looked at one by one.

**It raises:**

| | |
|---|---|
| `AssertionError` | A promise broke, or was not checked: no run got to an assertion in it, or to one of its own `assert`s. It lists every promise: `kept`, `broken`, or `not checked`, with the number of runs. For a broken one it adds the text of `case.explain()` for the first run that broke it, what that run logged, the line of the `assert`, and its message. A promise is named by its function, with spaces for the underscores. |
| `TypeError` | No promise is given, one is not a function, or one returned something, as `return a == b` does in place of `assert a == b`. |
| what a promise raises | when that comes from anything but an `assert`, `pytest.fail`, or a `pytest.raises` in which nothing was raised, each of which breaks the promise. The runs end there. |

It also raises what `cases` raises. That, and what a promise raises other than from an `assert`, carries a note of the promises broken in the runs before it.

## `restores(thing, *more)`

Gives a function for `before` that puts fakes back as they are now:

```python
for case in cases(target, boundaries, before=restores(slack, bucket)):
    ...
```

It puts back the items of a list, dict, set, deque, or bytearray, and the attributes of any other object. The same goes for what those hold in turn, such as a list in an attribute, or a fake in a fake. Every object stays the one it is, so the code sees the change through its own references.

- **Make the fake in the test**, and call `restores` before anything changes it. A fake that several tests share is put back as the test before left it. So is a cache that the code keeps for the life of the process: empty it instead, as below.
- **Clients, loggers, and other objects of a library's classes** stay as they are, and so do those of most of Python's own classes. Give such an object itself to have it put back.
- **An iterator or an open file** cannot go back to where it was, and raises `TypeError`. In the fake, keep a list and a position in it instead of `iter([...])`.
- **What a case holds of a fake is put back too.** If `target` returns `slack.posts`, copy it: `list(slack.posts)`.

For caches, files, and anything else, write a function, and call what `restores` gives in it:

```python
put_back = restores(slack)


def before():
    put_back()
    app.names = {}
    lookup.cache_clear()
```

## `Boundary(owner, name, answer=None, failures=())`

An outside call. See [Boundaries](boundaries.md).

| Argument | |
|---|---|
| `owner`, `name` | The call is `owner.name`. |
| `answer` | Called with the arguments of the call, to give what it returns. Without it, the call that was replaced answers. |
| `failures` | The ways the call fails. A boundary without any is only answered and recorded, and if none has any, only the run with nothing failing is made. |

## `raises(make, *, answered=False, when=None)`

A [`Failure`](#failurelabel-act-answeredfalse-whennone) that raises what `make()` gives: an exception class, or a function that builds an exception. Its label is the exception's `repr`.

## `returns(label, make, *, answered=False, when=None)`

A `Failure` that returns what `make()` gives. For a stream, that is an item in place of the one that was to come, or one more at its end.

- **`when`**: called with the arguments of each call, as the call is made. A call it does not hold for has no run failing it this way.
- **`answered`**: the call is answered before it fails, so what the answer does is done. If the answer raises, the code gets that instead. The output adds `after answering` to the label.

## `Failure(label, act, answered=False, when=None)`

A failure of your own. `act` is called with the arguments of the call, and what it returns or raises is what the code gets. For an async call or a stream it can be an `async def`.

A failure is a frozen dataclass, so `dataclasses.replace(failure, answered=True)` gives another that differs in that alone.

What it is given can be read back, as in `case.failure.answered`. To see which failure a run had, keep it in a name and compare with `is`: `case.failure is TIMED_OUT`.

## `Case`

One run.

| | |
|---|---|
| `result` | What `target` returned. |
| `failed_call`, `failure` | The call this run failed first, and how. `None` in the run with nothing failing. |
| `calls` | Every call the run made, in order, those that failed included. |
| `calls_to(boundary)` | A list of those of `calls` made to one boundary, given as the `Boundary` or its `name`, as `"put"` for `Bucket.put`. `len(case.calls_to("put"))` counts the attempts, and `not case.calls_to("put")` says there were none. Each step of a stream is one. A name no boundary has raises `ValueError`. |
| `failed_calls` | Every call that failed, in order: later tries and what the code did about a failure too. |
| `failed(boundary)` | A list of those of `failed_calls` made to one boundary, given as for `calls_to`. It is empty if none failed. |
| `failed_at` | The position in `calls` of `failed_call`, from 0. `None` where there is no such call. |
| `str(case)` | One line: which calls failed, and how. |
| `case.explain()` | A few lines: that, where the call was made, what was called after it, and `result`. For the run with nothing failing, every call it made, the boundaries it did not call, and [what else it used outside the process](#calls-that-are-not-among-the-boundaries). |

### Calls that are not among the boundaries

In the run with nothing failing, footfault notes what the code opens, changes, starts, or connects to, and lists what no boundary covers: files and directories, programs, sockets, and SQLite databases. Each line of code is listed once for each function it calls.

- The name is that of the function your code calls, such as `subprocess.run` or `Path.write_text`. Name its owner as [your code looks it up](boundaries.md#choose-the-owner). A bare `open` is `Boundary(builtins, "open")`.
- Python reports these calls to [audit hooks](https://docs.python.org/3/library/audit_events.html). A library written in C may not report its own.
- Left out are what a boundary's own call does, imports, what coverage.py does to measure, and files read from Python, a library, or the system, such as certificates and time zones.

## `Call`

One call of a run.

| | |
|---|---|
| `boundary` | The `Boundary` it was made to. |
| `args`, `kwargs` | The arguments, as `answer` got them. They are the objects themselves, so a list the code changes later is seen changed. For a step of a stream, they are those the stream was made with. |
| `step` | Which step of a stream it was, from 0. `None` for any other call. |
| `failure` | The failure it met, or `None`. |

A call whose answer raised, under a failure with `answered=True`, still has that failure.

## With pytest

footfault comes with a plugin that needs no setup. When a test fails while it looks at a case, in the loop or after leaving it, the text of `case.explain()` is added to the error. If the assertion's message is the case, as in `assert ok, case`, the first line is not repeated.

With `-v`, pytest ends with a line for each passing test that looked at cases: how many runs there were, how many of them failed a call to each boundary, and the first calls that are not among the boundaries. A call that was let through after 100 tries is told under it. With `-vv`, each promise the test gave to `check` follows, with how many runs it was checked on.

A case taken out of a list is not known to be looked at. Give it as the message: `assert not broken, broken[0].explain()`.
