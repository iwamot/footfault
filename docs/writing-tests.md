# Writing tests that find bugs

A test with footfault finds a bug when a run goes down the path the bug is on, and an assertion breaks there. This guide is about both: choosing what fails, and saying what must hold.

The [examples](examples.md) show whole tests.

- [Answer the calls](#answer-the-calls)
- [Choose the failures](#choose-the-failures)
- [Choose what to assert](#choose-what-to-assert)
- [Check the assertions](#check-the-assertions)
- [Test async code](#test-async-code)
- [Test code that can hang](#test-code-that-can-hang)
- [Fail what the code does about a failure](#fail-what-the-code-does-about-a-failure)
- [Read a failing test](#read-a-failing-test)
- [Find the failures no test reaches](#find-the-failures-no-test-reaches)
- [See every run that breaks an assertion](#see-every-run-that-breaks-an-assertion)
- [Check that the test can fail](#check-that-the-test-can-fail)

## Answer the calls

For a call that only returns something, give the patch a `fake`.

For a service that remembers things, write a fake that remembers them too, and patch its methods, which then answer themselves. The assertion can then be about what the service holds:

```python
slack = FakeSlack()
patches = [
    Patch(function, failures=[Failure(TimeoutError)])
    for function in (slack.chat_postMessage, slack.chat_update, slack.reactions_add)
]
for result in run(lambda: reply(slack), patches, reset=[slack]):
    assert not slack.reactions
```

`reset` puts the fake back as it was ahead of each run, so that no run sees what another left in it. List all the fakes: `reset=[slack, bucket]`. A cache that the code keeps, or a file, is for `before`, [a function of your own](reference.md#what-each-run-starts-from).

Keep as much of the real client as you can, so that its own code runs too: subclass it, or give it a fake transport, as in the [HTTP example](examples.md#an-http-client-that-retries). With a method of the fake for each thing the service does, the output says which of them failed. A real thing that can run in the test, such as a file in a temporary directory or a local HTTP server, needs no fake: name the call that reaches it, and leave out `fake`.

## Choose the failures

List what the library really raises, and what the service really answers with:

| Call | Failures |
|---|---|
| `subprocess.run` | a `CompletedProcess` with a nonzero exit code, `subprocess.TimeoutExpired`, `FileNotFoundError` |
| `httpx` | `httpx.ConnectError`, `httpx.ReadTimeout`, `httpx.RemoteProtocolError`, `httpx.Response(503, request=httpx.Request("GET", url))` (without `request`, `raise_for_status()` raises `RuntimeError`, also for a 200 that a `fake` gives) |
| `botocore` | `ClientError` with a code such as `ThrottlingException`, `EndpointConnectionError`, `ReadTimeoutError`, `ConnectionClosedError` |
| a stream | what the library raises when the connection drops, and `Failure(StopAsyncIteration)`, with which it just ends early |
| `slack_sdk`, async | `SlackApiError` with an error code, `aiohttp.ServerDisconnectedError`, `TimeoutError` |
| files | `PermissionError`, `OSError(errno.ENOSPC, "No space left on device")` |

Fail as the real call would with the arguments it gets. `shutil.rmtree(path, ignore_errors=True)` never raises, and `subprocess.run` raises `CalledProcessError` only with `check=True`.

Then go through these:

- **A call the code retries** needs nothing added: it fails once, and in another run until the code gives up. Make the wait between retries short in the test, or answer it: `Patch(time.sleep, fake=lambda seconds: None)`.
- **A call the code makes again, or something it reads twice,** also needs a failure during which the other side changes, since someone else can change it between the two. [Write that one yourself](#write-a-failure-of-your-own).
- **An answer the code is meant to act on is not a failure.** If a 404 means "not published yet", answer with it in a test of its own.
- **A failure of some calls only**, such as one program among those `subprocess.run` runs, takes `when`. It is called with the arguments of each call, which start with the instance for a method of a class. The calls it does not hold for get no run:

  ```python
  Failure(
      subprocess.CompletedProcess([], 23, "", ""),
      label="rsync exits 23",
      when=lambda args, **_: args[0] == "rsync",
  )
  ```

- **A failure that cannot happen as things stand**, such as a bank declining a charge it has already taken, takes `when` too. It is called as the call is made, so it can look at the fake:

  ```python
  Failure(
      Declined, when=lambda guest, amount, key: key not in bank.charges
  )
  ```

  Without it, a charge that went through and is asked for again is declined in some run, and an assertion breaks on what no bank does.

- **Two failures of the same exception** are told apart in the output by their messages, so give them different ones, or each a `label`.

### Write a failure of your own

Give `Failure` a function that takes the call's arguments, and raises or returns as the call would. It can do part of the work first:

```python
def half_written(path, text, *args, **kwargs):
    with open(path, "w") as file:
        file.write(text[: len(text) // 2])
    raise OSError(errno.ENOSPC, "No space left on device")


Patch(Path.write_text, failures=[Failure(half_written)])
```

or, for an async call or a stream, never come back:

```python
async def hang(*args, **kwargs):
    await asyncio.Event().wait()


Failure(hang)
```

**It can also change what the other side holds,** as someone else may do while the call fails. Here a download is cut off, and the object is replaced before the code tries again:

```python
def replaced(*args, **kwargs):
    store.objects["report"] = NEW
    raise ConnectionError("cut off")


patch = Patch(store.read, failures=[Failure(replaced)])
for result in run(download, [patch], reset=[store]):
    assert result.return_value in (OLD, NEW), result
```

This finds a retry that writes the new object over what the first try got, and leaves the end of the old one after it. A failure that only cuts the download off does not find it, as both tries then read the same object. `NEW` has to be shorter than `OLD` here, or it covers all that the first try wrote.

## Choose what to assert

### Find what the code promises

Most of them are already written down, in the code under test:

- **What it tells people.** "You were not charged" has to be true in every run that says it. So do an exit code, `ok=True`, and a message that someone acts on.
- **Its docstrings and comments.** "All orders of the day" is broken by a list that stops at the page that failed.
- **What it opens, locks, or marks.** Each has to be closed, released, or taken off in the end.

If none comes to mind, list the ways the runs end, and judge each one:

```python
endings = {}
for result in run(target, patches, before=prepare):
    ending = f"{result.return_value}, left {sorted(bucket.objects)}"
    endings.setdefault(ending, []).append(str(result))
for ending, runs in endings.items():
    print(f"{ending}\n    {len(runs)} runs, such as: {runs[0]}")
```

Put in `ending` all that a run leaves behind. Is what people are told true, given what was left? An ending you would not accept is a bug, and what it breaks is the promise to test.

Some questions the code cannot answer, such as whether a message may arrive twice, or an exception may get out. Ask whoever decides what the code should do, rather than allow it in the test without a word.

### Shapes of assertions

Most assertions have one of these shapes:

| Assertion | How to check it | A bug it finds |
|---|---|---|
| All or nothing | The state is that of a run with nothing failing, or as it was before | Files left by a half-finished job |
| Nothing is left open | In `target`, count what is open and return the count | A stream closed only when it is read to its end |
| Nothing happens twice | Count what arrived for each thing sent | A retry of a whole batch, which sends again what had gone through |
| It says so when it fails | A result that is not whole says it is not | An error reported as "nothing found" |
| It recovers | After a failure that passes, the result is whole | A retry that skips an item |
| The error tells the cause | The error that gets out is the failure that was put in, or names it | A clean-up that fails, and whose error hides the first one |
| What the code remembers is true | What it keeps, such as a status or a cache, matches what the other side holds | A bucket noted as created before the call that creates it, which failed |

Some habits help:

- **Compare with the run in which nothing fails.** It comes first, so it can say what a whole result is:

  ```python
  results = run(target, patches, before=prepare)
  whole = next(results).return_value

  def a_result_is_whole_or_says_what_failed(result):
      assert result.return_value == whole or result.return_value.error

  check(results, a_result_is_whole_or_says_what_failed)
  ```

- **Check both directions.** "Everything marked as uploaded is there" misses an upload that was never marked. Add "everything there is marked".
- **Say how each kind of failure must end.** "The reply is whole, or it ends with a note" is kept by code that retries what it should not. Write an assertion for each: `len(result.failed_calls(to=slack.send)) == 1` is a failure that passed, and more than one is one that stayed. To tell kinds apart, keep the failures in names and look for them: `TIMED_OUT in result.failures()`. The [HTTP example](examples.md#an-http-client-that-retries) does both.
- **Assert one thing in each function.** A function that asserts several is named after none of them, and the first to break hides the others. [Give each a name and check them together](#check-the-assertions).
- **Leave out runs in which the assertion cannot hold, and no others.** If deleting a file is what failed, the file is still there: `if not result.failed_calls(to=Path.unlink):`. Leaving out every run with several failures would hide bugs.
- **Read a database through another connection.** The one the code used also sees what it never committed.
- **Do a second go in `target`.** Once a run has ended, the calls are the real ones again. To check that the code recovers when it is run once more, have `target` run it twice.
- **Look at every call that failed.** More than one can. `result.failed_calls()` has them all, and `result.failures()` how each failed.
- **Count the attempts.** `result.calls(to=slack.send)` lists every call to it, failed or not. After a refusal that is not to be retried, `len(result.calls(to=slack.send)) == 1`.

## Check the assertions

Write each assertion as a function, and give them all to `check`. It makes the runs once, and an assertion that breaks does not hide the others:

```python
def test_the_backup_when_a_call_fails():
    def the_exit_code_is_true(result):
        assert (result.return_value == 0) == is_backed_up()

    def a_failed_backup_leaves_no_dump(result):
        if result.return_value != 0 and not result.failed_calls(to=Path.unlink):
            assert not dumps()

    check(
        run(main, patches, before=prepare),
        the_exit_code_is_true,
        a_failed_backup_leaves_no_dump,
    )
```

An assertion is a function that takes the result of a run and asserts. Its name is what must hold, as you would say it. `check` calls each one right after each run, so they can look at what the run left behind, as the body of a loop can.

When some break, the test names them, tells how many runs broke each, and shows the first of those runs:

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

- **What that run logged is shown with it**, its last 20 lines, and for a logged exception its last line. The log pytest captures is of every run.
- **Leave out the runs an assertion says nothing about** with `if`, [and no others](#shapes-of-assertions). A run counts for an assertion when it got to an `assert` in it.
- **An assertion that got to none in any run is reported**, as `not checked`. It passed without looking at anything: the failure it is about is not among those listed, its condition is wrong, or it loops over nothing. So is one with an `assert` that no run got to, by the line of that.
- **Say what must hold with `assert`**, rather than with a `pytest.fail` under an `if`. A run in which that is not called does not count. [What else counts.](reference.md#checkresults-assertions)
- **To compare with the run in which nothing fails**, take it first: `results = run(...)`, `whole = next(results).return_value`, then `check(results, ...)`.
- **To be sure how many runs were made**, compare what `check` returns, the number of runs it was given: `assert check(results, ...) == 2 * len(FAILURES)`.
- **`pytest.fail`, and a `pytest.raises` in which nothing was raised,** break an assertion as an `assert` that fails does.
- **What an assertion raises otherwise** ends the test at once, as a mistake in the test does. So does what `run` raises. Either is shown with the assertions broken in the runs before it, as these are often what led to it.
- **A helper of your own named `check`** hides this one in the test file. Give it another name.
- **For a single assertion, a loop does as well**: `for result in run(...): assert ..., result`. It ends at the first run that breaks the assertion, unless [each run is a subtest](#see-every-run-that-breaks-an-assertion).

**An assertion that some parameters of the test cannot reach** is given to `check` for the others only. Otherwise it is reported as `not checked` where there is no file to download:

```python
@pytest.mark.parametrize("files", [[], ["notes.txt"]])
def test_the_reply_when_a_call_fails(files):
    ...
    assertions = [the_thread_is_left_with_one_reply]
    if files:
        assertions.append(a_download_that_fails_for_good_fails_the_reply)
    check(results, *assertions)
```

Given this way, it is still reported if it stops being reached where there is a file. The same goes for an assertion with an `if` and an `else` of which a parameter reaches one: make it two.

**What should never happen** is said by an `assert` that every run gets to, as `assert ending(result) != "claimed"`. An `else: assert False` that no run gets to is reported.

**Assertions that depend on how the run ended** share one function that names the ending. Each assertion is then about one ending, where a loop would have a chain of `if`, `elif`, and `continue`:

```python
def ending(result):
    if result.return_value != 0:
        return "failed"
    if not is_backed_up():
        return "claimed"
    return "backed up"


def a_failed_backup_leaves_no_dump(result):
    if ending(result) == "failed":
        assert not dumps()


def no_backup_is_claimed_that_is_not_there(result):
    assert ending(result) != "claimed"
```

**Assertions that several tests share** come from a function that returns them, given what they look at:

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

## Test async code

Count what is open **inside `target`**, before it returns. When the event loop ends, it closes what was left open, and it looks as if the code had done it.

A stream the code just drops can be closed even earlier, by the loop, as soon as another task gets a turn. To tell that from the code closing it, note who does:

```python
async def events():
    opened_by = asyncio.current_task()
    try:
        yield "a"
        yield "b"
    finally:
        if asyncio.current_task() is not opened_by:
            dropped.append("events")
```

**To have tasks take turns, let the answers wait.** An answer that awaits nothing gives no other task a turn, so tasks that should overlap run one after the other. Put `await asyncio.sleep(0)` in the methods of the fake. A call that fails returns at once too, unless its `Failure` has an `async def` that waits.

## Test code that can hang

Where a failure can leave the code waiting for something that never comes, set a time limit, and the test fails and names the run rather than hang. In async code, put `async with asyncio.timeout(5):` in `target`. For other code, use [pytest-timeout](https://pypi.org/project/pytest-timeout/), or stop the test with Ctrl-C: both name the run. Each run that hangs waits for the whole limit, so keep it short, and give the code's own time limits a short value in the test.

## Fail what the code does about a failure

After a failure, code does more: it retries, deletes what it made, or posts a note. Those calls can fail too, and after every call has failed alone, `run` adds the runs in which they do:

- **A call the code tries again** fails on every try, until the code gives up. With the run in which it fails once, that covers a retry that helps and one that does not.
- **A clean-up or a note** fails in each way listed for its patch. So does what the code does about that, and so on.

There is nothing to ask for. Give those calls patches with failures, as any other. Where the code took no new path, the call is failed only in the first way listed, so put the failure that matters most first.

**Calls that have nothing to do with each other** fail together when they are to one patched function, such as searches of several stores in turn. One more run fails all of them, and shows what is said when every search failed. If the code stops when the first fails, that one succeeds and those after it fail. So an assertion about the first failure alone can break there: look at all of `result.failures()`.

**Calls to different functions do not fail together** unless one was made because the other failed. To test what happens when both services are down, have one of them fail in `target` itself. [What else can be missed.](reference.md#runtarget-patches--reset-before)

**Code that never gives up** gets through after 100 tries, so the run ends. For code that gives up later than that, lower its number of tries in the test: `pytest -v` tells which calls were let through.

## Read a failing test

An assertion that breaks under `check` is told with [the first run that broke it](#check-the-assertions). A test that fails in any other way while looking at a run, as in a loop, shows with pytest what happened in that run:

```text
E   footfault: call #2 to subprocess.run(['rsync', 'shop.dump', 'backup:']) failing with exit 23
E   footfault: call #2 was made at backup.py:42 in run
E   footfault:     from backup.py:88 in upload
E   footfault:     from backup.py:120 in main
E   footfault: after that: subprocess.run(['rm', 'shop.dump'])
E   footfault: the target returned 0
```

`on every try` after a failure means that each time the code tried the call again, it failed too. In "after that", `(failed)` marks a later call that met a failure too.

Arguments are shown as they are after the run, and cut to fit the line. Do not put real credentials in a test: they would show here.

In a loop under unittest, or for a result kept in a list, give the text yourself. `str(result)` is the first line, and `result.explain()` all of them:

```python
class TestBackup(unittest.TestCase):
    def test_exit_code_is_true(self):
        for result in run(main, patches):
            with self.subTest(str(result)):
                exited_0 = result.return_value == 0
                self.assertEqual(exited_0, is_backed_up(), result.explain())
```

### When the log is long

What the code logs is captured from every run of the test, so pytest can show far more log than the failing run wrote. `pytest --show-capture=no` leaves it out, and keeps the lines above.

`check` shows the log of the run it tells, so this is for a loop over the runs. To read the log of the failing run there, mark where each run starts:

```python
def prepare():
    bucket.objects.clear()
    logging.warning("---- next run")
```

Given as `before=prepare`, it leaves the failing run's log after the last mark, since a failed `assert` ends the test. Under `check` the runs go on, so the last mark is the last run's.

## Find the failures no test reaches

An `except` that no test enters is a failure the code prepared for and nobody tried. After the tests ran under coverage, list them:

```text
$ pytest --cov
$ python -m footfault untested
app/reply.py:212 except TimeoutError, in send_reply
app/store.py:40 except OSError, in Store.save
2 of 31 places that catch a failure were entered by no test.
```

Each line is a place to aim a test at: which outside call raises that, and what the code promises when it does. An `except` counts as entered when any line of what it does ran, in any test.

- **It reads the coverage data of the last run**, `.coverage` in the directory it is run in, or the file given: `python -m footfault untested path/to/.coverage`. It needs `coverage` installed, as `pytest-cov` brings.
- **A handler that is entered is not thereby checked.** What the code promises there is still for a test to assert.
- **A failure the code does not catch is not listed.** `run` is what finds those.

## See every run that breaks an assertion

`check` goes on after an assertion breaks, and tells how many runs broke it. In a loop, an `assert` that fails ends the test at the first run that breaks it. With subtests the others run too, and which ones break often tells the cause. `subTest` above does this for unittest; pytest has `subtests` from version 9:

```python
def test_exit_code_is_true(subtests):
    for result in run(main, patches):
        with subtests.test(str(result)):
            assert (result.return_value == 0) == is_backed_up()
```

Put the `with` in the loop itself. In a helper that yields the results, it cannot catch what the test raises. What `target` raises still ends the runs: have it catch and return the exception.

## Check that the test can fail

A passing test does not show whether a path was reached. Five checks do:

- **Run pytest with `-v`.** It ends with what each passing test tried. A patch with `x0` was never failed:

  ```text
  test_backup.py::test_the_exit_code_is_true: 13 runs, failing subprocess.run x9, os.replace x3, Path.unlink x0
  ```

- **Run pytest with `-vv`.** Each assertion given to `check` follows, with the runs it was checked on. One about a single failure is checked on few. One meant for most runs that is checked on few leaves too many out:

  ```text
  test_backup.py::test_a_failed_backup_leaves_no_file: 13 runs, failing subprocess.run x9, os.replace x3
      checked on 12 runs: a backup that failed says so
      checked on 1 run: a failed backup leaves no file
  ```

- **Look at what gets failed.** `print(next(run(target, patches)).explain())` lists the calls that are failed, and the patches that were not called. One that is called only after a failure, such as a clean-up, is among them, and is failed in the runs after.
- **Look for calls you left out.** The same text lists the files, programs, and connections that the code used and no patch covers. Each can fail too:

  ```text
  not patched: Path.open('/backups/shop.dump') at backup.py:14 in dump
  not patched: os.remove('/backups/shop.dump') at backup.py:22 in compress
  ```

  Add those whose failure matters to an assertion. Calls that a stand-in answers without going outside are not listed.
- **Break the code on purpose.** Take out a clean-up, catch the wrong exception, report success after the last retry. If the test still passes, it needs another assertion or another failure.
