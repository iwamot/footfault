# Reference

Everything here is imported from `footfault`.

- [`run`](#runtarget-patches--args-kwargsnone-reset): run the code with each call failing
- [`check`](#checkresults-assertions): check several assertions on those runs
- [`Patch`](#patchfunction--fakenone-failures) and [`Failure`](#failureeffect--labelnone-whennone): what is replaced, and how it fails
- [`Result`](#result) and [`Call`](#call): what happened in a run
- [With pytest](#with-pytest)

## `run(target, patches, *, args=(), kwargs=None, reset=())`

Runs `target` once with nothing failing, then once for each way its outside calls can fail. It yields a [`Result`](#result) after each run.

```python
for result in run(
    reply,
    args=[slack, "What is it?"],
    kwargs={"channel": "C1"},
    patches=[Patch(slack.send, failures=[Failure(TimeoutError)])],
    reset=[slack, lookup.cache_clear],
):
    assert not slack.open_streams
```

| Argument | |
|---|---|
| `target` | The function under test. It can be an `async def`, or a generator, whose items are then taken. |
| `patches` | A list with a [`Patch`](#patchfunction--fakenone-failures) for each outside call. |
| `args` | A list of the positional arguments to call `target` with, or [a function that makes it](#what-the-target-is-called-with). |
| `kwargs` | A dict of the keyword arguments, or [a function that makes it](#what-the-target-is-called-with). |
| `reset` | A list of what to put back ahead of every run. [How it works.](#what-each-run-starts-from) |

### What the target is called with

Every run gets the same arguments. Put back what a run changes with `reset`.

Where that is not enough, give `args` a function that returns the list, or `kwargs` one that returns the dict. It is called ahead of every run, after `reset`. Use it for something a run uses up, such as a message that is half sent:

```python
async def begun():
    message = Message(slack)
    await message.append("Hel")
    return [message, "lo"]


runs = run(Message.append, args=begun, patches=patches, reset=[slack])
```

- It can be an `async def`, and runs on the same event loop as the target.
- The calls it makes to patched functions are answered as usual. They never fail, and are not in `result.calls()`.

### What each run starts from

| In `reset` | Ahead of every run |
|---|---|
| a fake, a list, a dict, or a set | It is put back as it was when `run` was called, with what it holds. |
| a function, such as `lookup.cache_clear` | It is called. Use one for a cache, a file, or anything else. |

The list is gone through in order.

- **Make the fake in the test.** One that several tests share is put back as the test before left it.
- **A client or a logger inside a fake is left alone.** To put it back too, give it in the list itself.
- **An iterator cannot be put back**, and raises `TypeError`. In the fake, keep a list and a position in it.
- **If `target` returns something the fake holds, return a copy**: `list(slack.posts)`. The original is put back too.

### Which calls fail

1. **Each call alone**, in each way its patch lists.
2. **What the code does about a failure.** A retry fails until the code gives up. A clean-up or an error report fails too.
3. **Every call to one patched function**, as when a service is down.

You do not choose these runs. They go on until none takes a new path through your code, and are the same every time.

**List the failure that matters most first** in `failures`. Where a later call opens no new path, only the first is tried.

**Code that never gives up** is let through after 100 tries, and `str(result)` says so. If yours gives up later than that, lower its number of tries in the test.

**These are not tried:**

- several patched functions down at once, each on its own account
- some calls to one function failing and others not, beyond the runs above
- a failure that matters only in some state, when it is not the first listed and nothing else about the run is new

To test one of these, make it happen in `target` or in a `fake`.

### Errors

| | |
|---|---|
| `NoCallToFailError` | No call that can fail was made. [What to do](patches.md#nocalltofailerror-no-call-that-can-fail-was-made) |
| `InconsistentCallsError` | The runs did not make the same calls. [What to do](patches.md#inconsistentcallserror-the-runs-did-not-make-the-same-calls) |
| `TypeError` | A `fake` does not take the arguments of the call, or `reset` has something that cannot be put back. |
| `ValueError` | The same function is patched twice. |
| `RuntimeError` | [Another run is going on](patches.md#one-run-at-a-time) in the process. |

What `target` raises with nothing failing comes out as it is. In the other runs it is in [`result.raised`](#result), and comes out if the test goes on to the next run without looking at it. Notes on it tell which run it was.

## `check(results, *assertions)`

Checks several assertions on the same runs, and returns the number of runs. One that breaks does not hide the others.

```python
def nothing_is_left_open(result):
    assert not slack.open_streams


def a_refusal_is_not_retried(result):
    if REFUSED in result.failures():
        assert len(result.calls(to=slack.send)) == 1


check(
    run(target, patches, reset=[slack]),
    nothing_is_left_open,
    a_refusal_is_not_retried,
)
```

An assertion is a function that takes a [`Result`](#result). Name it after what must hold: the name is what a failing test shows.

When one breaks, `check` raises an `AssertionError` that lists each as `ok`, `broken`, or `not checked`, and [tells of the first run that broke it](writing-tests.md#check-the-assertions).

**`not checked`** means that no run got to an `assert` in it, or to one of its `assert`s, so it would pass whatever the code does. Its condition is wrong, or the failure it is about is not listed. A helper named `assert...`, `pytest.raises`, and an `assert` in a function it calls count too. `pytest.fail` under an `if` does not.

## `Patch(function, *, fake=None, failures=())`

An outside call to replace. See [Patches](patches.md).

| Argument | |
|---|---|
| `function` | The function or the method itself, such as `subprocess.run` or `client.send`. |
| `fake` | A function that answers the call when it does not fail, with the same arguments. Without it, `function` itself is called. |
| `failures` | A list of the ways the call [fails](#failureeffect--labelnone-whennone). Without any, the call is recorded and never fails. |

## `Failure(effect, *, label=None, when=None)`

One way a call fails. `effect` says how:

| `effect` | |
|---|---|
| an exception, or the class of one | The call raises it. |
| a function | It runs in place of the call, with its arguments. What it returns or raises is what the code gets. For an async call or a stream it can be an `async def`. |
| anything else | The call returns it. For a stream, it is an item in place of the one that was to come, or one more at its end. |

- **`label`**: how the output names the failure. Without it, that is the exception, the value, or the name of the function.
- **`when`**: which calls fail this way. It is called with the arguments of each, and returns true or false.

To see which failure a run had, keep it in a name: `TIMED_OUT in result.failures()`.

## `Result`

What came of one run.

| | |
|---|---|
| `return_value` | What `target` returned. For a generator, a list of its items, up to where it raised. |
| `raised` | The exception `target` raised, or `None`. |
| `calls(*, to=None)` | The calls to patched functions, in order, whether they failed or not. `to` keeps those to one function: `result.calls(to=bucket.put)`. |
| `failed_calls(*, to=None)` | Those of them that failed. |
| `failures(*, to=None)` | How each of those failed, in the same order: `REFUSED in result.failures()`. |
| `str(result)` | Which calls failed, and how, in one line. |
| `explain()` | What happened in the run, in a few lines. For the run with nothing failing, it lists the calls that the others fail, and [what else the code used](#calls-that-are-not-patched). |

### Calls that are not patched

`explain()` of the run with nothing failing lists the files, programs, sockets, and SQLite databases the code used that no patch covers:

```text
not patched: Path.open('/backups/shop.dump') at backup.py:14 in dump
```

The name is what to [patch](patches.md#choose-the-calls): `Patch(Path.open)`. A library written in C may use some that are not listed.

## `Call`

One call to a patched function.

| | |
|---|---|
| `function` | The function or the method, as given to `Patch`: `call.function == bucket.put`. |
| `args`, `kwargs` | The arguments the code gave. |
| `failure` | How it failed, or `None`. |

## With pytest

The plugin that comes with footfault needs no setup.

- **When a test fails while it looks at a run**, the error shows what happened in that run.
- **`pytest -v`** ends with how many runs each test made, and which calls they failed.
- **`pytest -vv`** adds each assertion given to `check`, with how many runs it was checked on.
- **`pytest --footfault-untested src`** lists the functions that [no test runs](writing-tests.md#find-what-has-no-test). The setting `footfault_pure` names those to leave out.
