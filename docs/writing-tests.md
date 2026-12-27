# Writing tests that find bugs

A test finds a bug when a failure takes the code to it, and an assertion breaks there. So a good test needs two things: failures that really happen, and assertions that say what must hold.

For whole tests to start from, see the [examples](examples.md).

- [Answer the calls](#answer-the-calls)
- [Choose the failures](#choose-the-failures)
- [Choose what to assert](#choose-what-to-assert)
- [Check the assertions](#check-the-assertions)
- [Test async code](#test-async-code)
- [Read a failing test](#read-a-failing-test)
- [Check that the test can fail](#check-that-the-test-can-fail)
- [Find what has no test](#find-what-has-no-test)

## Answer the calls

Pick the simplest that works for each call:

| The call | What to give |
|---|---|
| only returns something | a `fake` that returns it: `Patch(subprocess.run, fake=...)` |
| is to a service that remembers things | a fake of the service, with its methods patched: `Patch(slack.send)` |
| can be made for real, such as to a file in a temporary directory | nothing: `Patch(Path.write_text)` |

With a fake that remembers, an assertion can look at what the service was left with:

```python
slack = FakeSlack()
patches = [
    Patch(function, failures=[Failure(TimeoutError)])
    for function in (slack.chat_postMessage, slack.chat_update, slack.reactions_add)
]
for result in run(reply, args=[slack], patches=patches, reset=[slack]):
    assert not slack.reactions
```

`reset` puts the fake back ahead of each run. For a cache or a file, add a function that resets it: `reset=[slack, lookup.cache_clear]`. [More on `reset`.](reference.md#what-each-run-starts-from)

Keep the real client where you can, on a fake transport, so that its own code is tested too. The [HTTP example](examples.md#an-http-client-that-retries) does this.

## Choose the failures

List what the library really raises, and what the service really answers with:

| Call | Failures |
|---|---|
| `subprocess.run` | a `CompletedProcess` with a nonzero exit code, `subprocess.TimeoutExpired`, `FileNotFoundError` |
| `httpx` | `httpx.ConnectError`, `httpx.ReadTimeout`, `httpx.RemoteProtocolError`, `httpx.Response(503, request=httpx.Request("GET", url))` (`raise_for_status()` needs the `request`) |
| `botocore` | `ClientError` with a code such as `ThrottlingException`, `EndpointConnectionError`, `ReadTimeoutError` |
| `slack_sdk`, async | `SlackApiError` with an error code, `aiohttp.ServerDisconnectedError`, `TimeoutError` |
| a stream | what the library raises when the connection drops, and `Failure(StopAsyncIteration)`, with which it ends early |
| files | `PermissionError`, `OSError(errno.ENOSPC, "No space left on device")` |

Put the failure that matters most first. [Where a later call opens no new path, only the first is tried.](reference.md#which-calls-fail)

Retries need nothing added: a call the code tries again fails once in one run, and until the code gives up in another. Take the wait out of the test with `Patch(time.sleep, fake=lambda seconds: None)`.

### Fail only some calls

`when` gets the arguments of each call, and says whether it can fail this way. Use it for one program among several:

```python
Failure(
    subprocess.CompletedProcess([], 23, "", ""),
    label="rsync exits 23",
    when=lambda args, **_: args[0] == "rsync",
)
```

Or for a failure that cannot always happen. A bank does not decline a charge it has already taken:

```python
Failure(Declined, when=lambda guest, amount, key: key not in bank.charges)
```

### Write a failure of your own

Give `Failure` a function. It runs in place of the call, so it can do part of the work first:

```python
def half_written(path, text, *args, **kwargs):
    with open(path, "w") as file:
        file.write(text[: len(text) // 2])
    raise OSError(errno.ENOSPC, "No space left on device")


Patch(Path.write_text, failures=[Failure(half_written)])
```

It can never come back:

```python
async def hang(*args, **kwargs):
    await asyncio.Event().wait()
```

Or it can change what the other side holds, as someone else may do between two tries:

```python
def replaced(*args, **kwargs):
    store.objects["report"] = NEW
    raise ConnectionError("cut off")
```

## Choose what to assert

### Find what the code promises

Most promises are already written down, in the code under test:

- **What it tells people.** "You were not charged" has to be true in every run that says it. So do an exit code and a return value.
- **Its docstrings and comments.** "All orders of the day" is broken by a list that stops at the page that failed.
- **What it opens, locks, or marks.** Each has to be closed, released, or taken off in the end.

If none comes to mind, list the ways the runs end:

```python
endings = {}
for result in run(target, patches, reset=[bucket]):
    ending = f"{result.return_value}, left {sorted(bucket.objects)}"
    endings.setdefault(ending, []).append(str(result))
for ending, runs in endings.items():
    print(f"{ending}\n    {len(runs)} runs, such as: {runs[0]}")
```

An ending you would not accept is a bug, and what it breaks is the promise to test.

### Shapes of assertions

| Assertion | How to check it | A bug it finds |
|---|---|---|
| All or nothing | What is left is all of it, or what was there before | Files left by a half-finished job |
| Nothing is left open | Count what is open at the end of `target` | A stream closed only when it is read to its end |
| Nothing happens twice | Count what arrived for each thing sent | A retry of a whole batch, part of which had gone through |
| It says so when it fails | A result that is not whole says it is not | An error reported as "nothing found" |
| It recovers | After a failure that passes, the result is whole | A retry that skips an item |
| The error tells the cause | `result.raised` names the failure | A clean-up that fails, and whose error hides the first one |
| What it remembers is true | A status or a cache matches what the other side holds | A bucket noted as created, when creating it failed |

### Look at what failed

Often what must hold depends on the failure:

| To ask | Write |
|---|---|
| Did it fail in this way? | `if TIMED_OUT in result.failures():` |
| Did a call to this function fail? | `if result.failed_calls(to=Path.unlink):` |
| Did it raise? | `if result.raised is not None:` |
| Did it pass on a later try, or stay? | `len(result.failed_calls(to=slack.send))` is 1, or more |
| How many times was it tried? | `len(result.calls(to=slack.send))` |

- **Leave out only the runs in which the assertion cannot hold.** If deleting a file is what failed, the file is still there. Leaving out more would hide bugs.
- **Check both directions.** "Everything marked as uploaded is there" misses an upload that was never marked.
- **To check that the code recovers when run again**, have `target` run it twice. Once a run has ended, the calls are the real ones.
- **Read a database through another connection.** The one the code used also sees what it never committed.

## Check the assertions

Write each promise as a function named after it, and give them all to `check`:

```python
def test_a_backup_that_fails_is_told_and_leaves_nothing():
    def the_exit_code_is_true(result):
        assert (result.return_value == 0) == is_backed_up()

    def a_failed_backup_leaves_no_dump(result):
        if result.return_value != 0 and not result.failed_calls(to=Path.unlink):
            assert not dumps()

    check(
        run(main, patches, reset=[clear_backups]),
        the_exit_code_is_true,
        a_failed_backup_leaves_no_dump,
    )
```

A failing test names what broke, and shows the first run that broke it:

```text
E   AssertionError: 1 broken, of 2 assertions: a failed backup leaves no dump
E   ok: the exit code is true, in 13 runs
E   broken: a failed backup leaves no dump, in 2 of 9 runs, the first:
E       call #2 to subprocess.run(['rsync', 'shop.dump', 'backup:']) failing with exit 23
E       call #2 was made at backup.py:42 in run
E           from backup.py:88 in upload
E           from backup.py:120 in main
E       after that: no more calls
E       the target returned 1
E       the run logged:
E           WARNING backup: rsync failed, removing the dump
E           ERROR backup: could not remove shop.dump
E           PermissionError: [Errno 13] Permission denied: 'shop.dump'
E       broken at test_backup.py:31: assert not dumps()
E       assert not ['shop.dump']
```

**An assertion can also be `not checked`**: no run got to its `assert`, so it would pass whatever the code does. Its condition is wrong, or the failure it is about is not listed. If only some parameters of the test get there, give it to `check` for those only.

**To compare with the run in which nothing fails**, take that one first:

```python
results = run(target, patches, reset=[bucket])
whole = next(results).return_value


def a_result_is_whole_or_says_what_failed(result):
    assert result.return_value == whole or result.return_value.error


check(results, a_result_is_whole_or_says_what_failed)
```

**To share assertions between tests**, return them from a function:

```python
def nothing_is_left_open(slack):
    def no_message_is_left_streaming(result):
        assert not slack.open

    def the_reaction_comes_off(result):
        if not result.failed_calls(to=slack.reactions_remove):
            assert not slack.reacted

    return no_message_is_left_streaming, the_reaction_comes_off


check(results, *nothing_is_left_open(slack), the_reply_is_whole)
```

**For a single assertion**, a loop does as well: `for result in run(...): assert ..., result`.

## Test async code

Give `run` an `async def` as the target, and write the test itself as a plain `def`. An async generator can be the target too: its items are in `result.return_value`, as a list.

- **Count what is open before the event loop ends**, in a target that calls the function under test and then counts. When the loop ends, it closes what was left open, and it looks as if the code had done it.
- **To have tasks take turns, wait in the fake.** Put `await asyncio.sleep(0)` in its methods. Without it, tasks that should overlap run one after the other.
- **Where a failure can leave the code waiting, set a time limit**, such as `async with asyncio.timeout(5):` in `target`. The test then fails and names the run, rather than hang. For code that is not async, use [pytest-timeout](https://pypi.org/project/pytest-timeout/).

## Read a failing test

With pytest, a test that fails while it looks at a run shows what happened in it:

```text
E   footfault: call #2 to subprocess.run(['rsync', 'shop.dump', 'backup:']) failing with exit 23
E   footfault: call #2 was made at backup.py:42 in run
E   footfault:     from backup.py:88 in upload
E   footfault:     from backup.py:120 in main
E   footfault: after that: subprocess.run(['rm', 'shop.dump'])
E   footfault: the target returned 0
```

Calls are counted from 0. `on every try` means that each later try failed too, and `(failed)` marks any other call that did.

Arguments are shown, so do not put real credentials in a test.

**With unittest**, give the text yourself. With `subTest`, every run is checked, not only those up to the first that fails:

```python
for result in run(main, patches):
    with self.subTest(str(result)):
        self.assertEqual(result.return_value == 0, is_backed_up(), result.explain())
```

**When a loop logs a lot**, pytest shows the log of every run. Mark where each starts, and read what follows the last mark:

```python
def mark():
    logging.warning("---- next run")
```

Give it as `reset=[bucket, mark]`. `check` needs none of this: it shows the log of the run it tells.

## Check that the test can fail

A test that passes may have reached nothing. To find out:

- **Break the code on purpose.** Take out a clean-up, catch the wrong exception, report success after the last retry. If the test still passes, it needs another assertion or another failure.
- **Run `pytest -v`.** It ends with what each test tried. A patch with `x0` was never failed:

  ```text
  test_backup.py::test_the_exit_code_is_true: 13 runs, failing subprocess.run x9, os.replace x3, Path.unlink x0
  ```

  With `-vv`, it adds how many runs each assertion was checked on.
- **Look for calls you left out.** `print(next(run(target, patches)).explain())` lists what the code used that no patch covers:

  ```text
  not patched: Path.open('/backups/shop.dump') at backup.py:14 in dump
  not patched: os.remove('/backups/shop.dump') at backup.py:22 in compress
  ```

## Find what has no test

After the tests, `--footfault-untested` lists the functions of a folder that do more than build what they return from what they are given, and that no test gave to `run` as the target:

```text
$ pytest --footfault-untested src
src/shop/reply.py:40 send_reply: is async
src/shop/reply.py:71 note_failure: calls post, which uses httpx.post
src/shop/seen.py:12 Seen.add: may change self._names
3 of the 8 functions that do more than build what they return are the target of no test.
```

Each says why it is listed. What to do about one:

- **It makes calls that can fail.** Write a test with it as the target.
- **It is hard to test, or has no call that can fail.** Change the function: have it return a value where it changes one, or move the part that decides something to a function of its own.
- **It does only build what it returns.** Say so in the settings of pytest.

The code is read, not run, and a function is listed unless all it does is known to be harmless. What a library does is not known, so name those that only build values, and functions of your own that are listed for no good reason:

```toml
[tool.pytest.ini_options]
footfault_pure = ["yarl", "slack_sdk.models.blocks", "shop.price.total"]
```

A few effects go unseen, such as one of an operator that a class defines.
