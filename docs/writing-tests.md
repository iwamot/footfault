# Writing tests that find bugs

A test with footfault finds a bug when a run goes down the path the bug is on, and a promise breaks there. This guide is about both: choosing what fails, and saying what must hold.

The [examples](examples.md) show whole tests.

- [Answer the calls](#answer-the-calls)
- [Choose the failures](#choose-the-failures)
- [Choose the promise](#choose-the-promise)
- [Check the promises](#check-the-promises)
- [Test async code](#test-async-code)
- [Test code that can hang](#test-code-that-can-hang)
- [Fail what the code does about a failure](#fail-what-the-code-does-about-a-failure)
- [Read a failing test](#read-a-failing-test)
- [Find the failures no test reaches](#find-the-failures-no-test-reaches)
- [See every run that breaks a promise](#see-every-run-that-breaks-a-promise)
- [Check that the test can fail](#check-that-the-test-can-fail)

## Answer the calls

For a call that only returns something, give the boundary an `answer`.

For a service that remembers things, write a fake that remembers them too, and make its methods the boundaries, with no `answer`. The promise can then be about what the service holds:

```python
slack = FakeSlack()
boundaries = [
    Boundary(slack, name, failures=[raises(TimeoutError)])
    for name in ("chat_postMessage", "chat_update", "reactions_add")
]
for case in cases(lambda: reply(slack), boundaries, before=restores(slack)):
    assert not slack.reactions
```

`restores(slack)` puts the fake back as it is now ahead of each run, so that no run sees what another left in it. Give it all the fakes: `restores(slack, bucket)`. A cache that the code keeps, or a file, is for [a function of your own](reference.md#restoresthing-more).

Keep as much of the real client as you can, so that its own code runs too: subclass it, or give it a fake transport, as in the [HTTP example](examples.md#an-http-client-that-retries). With a method of the fake for each thing the service does, the output says which of them failed. A real thing that can run in the test, such as a file in a temporary directory or a local HTTP server, needs no fake: name the call that reaches it, and leave out `answer`.

**A fake must not call a boundary itself.** Its calls are counted and failed like those of the code. This is easy to miss with files: if `Path.write_text` is a boundary, a fake build tool that writes its output with it fails too. Have it use `open`.

## Choose the failures

List what the library really raises, and what the service really answers with:

| Call | Failures |
|---|---|
| `subprocess.run` | a `CompletedProcess` with a nonzero exit code, `subprocess.TimeoutExpired`, `FileNotFoundError` |
| `httpx` | `httpx.ConnectError`, `httpx.ReadTimeout`, `httpx.RemoteProtocolError`, `httpx.Response(503, request=httpx.Request("GET", url))` (without `request`, `raise_for_status()` raises `RuntimeError`, also for a 200 that an `answer` gives) |
| `botocore` | `ClientError` with a code such as `ThrottlingException`, `EndpointConnectionError`, `ReadTimeoutError`, `ConnectionClosedError` |
| a stream | what the library raises when the connection drops, and `raises(StopAsyncIteration)`, with which it just ends early |
| `slack_sdk`, async | `SlackApiError` with an error code, `aiohttp.ServerDisconnectedError`, `TimeoutError` |
| files | `PermissionError`, `OSError(errno.ENOSPC, "No space left on device")` |

Fail as the real call would with the arguments it gets. `shutil.rmtree(path, ignore_errors=True)` never raises, and `subprocess.run` raises `CalledProcessError` only with `check=True`.

Then go through these:

- **A call that changes something** also needs `answered=True`: the work is done, and the code cannot tell. This is where things happen twice. Do not leave it out: in [a study of cloud applications](https://www.usenix.org/conference/nsdi23/presentation/chen-yinfang), losing the first answer to a call showed 67 of the 73 bugs found.
- **A call the code retries** needs nothing more: it fails once, and in another run until the code gives up. Make the wait between retries short in the test, or answer it: `Boundary(time, "sleep", answer=lambda seconds: None)`.
- **A call the code makes again, or something it reads twice,** also needs a failure during which the other side changes, since someone else can change it between the two. [Write that one yourself](#write-a-failure-of-your-own).
- **The same failure in more than one way** need not be written again. `dataclasses.replace` changes one that is made:

  ```python
  refused = [raises(TimeoutError), raises(ConnectionError)]
  answer_lost = [replace(failure, answered=True) for failure in refused]
  ```

- **An answer the code is meant to act on is not a failure.** If a 404 means "not published yet", answer with it in a test of its own.
- **A failure of some calls only**, such as one program among those `subprocess.run` runs, takes `when`. It is called with the arguments of each call, which start with the instance where the owner is a class. The calls it does not hold for get no run:

  ```python
  returns(
      "rsync exits 23",
      lambda: subprocess.CompletedProcess([], 23, "", ""),
      when=lambda args, **_: args[0] == "rsync",
  )
  ```

- **A failure that cannot happen as things stand**, such as a bank declining a charge it has already taken, takes `when` too. It is called as the call is made, so it can look at the fake:

  ```python
  raises(Declined, when=lambda guest, amount, key: key not in bank.charges)
  ```

  Without it, the retry of a charge that went through is declined in some run, and a promise breaks on what no bank does.

- **Two failures of the same exception** are told apart in the output by their messages, so give them different ones.

### Write a failure of your own

`Failure(label, act)` takes a function that gets the call's arguments, and raises or returns as the call would. It can do part of the work first:

```python
def half_written(path, text, *args, **kwargs):
    with open(path, "w") as file:
        file.write(text[: len(text) // 2])
    raise OSError(errno.ENOSPC, "No space left on device")


Boundary(Path, "write_text", failures=[Failure("half written", half_written)])
```

or, for an async call or a stream, never come back:

```python
async def hang(*args, **kwargs):
    await asyncio.Event().wait()


Failure("hangs", hang)
```

**It can also change what the other side holds,** as someone else may do while the call fails. Here a download is cut off, and the object is replaced before the code tries again:

```python
def replaced(*args, **kwargs):
    store.objects["report"] = NEW
    raise ConnectionError("cut off")


boundary = Boundary(store, "read", failures=[Failure("cut off, and replaced", replaced)])
for case in cases(download, [boundary], before=restores(store)):
    assert case.result in (OLD, NEW), case
```

This finds a retry that writes the new object over what the first try got, and leaves the end of the old one after it. A failure that only cuts the download off does not find it, as both tries then read the same object. `NEW` has to be shorter than `OLD` here, or it covers all that the first try wrote.

## Choose the promise

### Find the promises

Most of them are already written down, in the code under test:

- **What it tells people.** "You were not charged" has to be true in every run that says it. So do an exit code, `ok=True`, and a message that someone acts on.
- **Its docstrings and comments.** "All orders of the day" is broken by a list that stops at the page that failed.
- **What it opens, locks, or marks.** Each has to be closed, released, or taken off in the end.

If none comes to mind, list the ways the runs end, and judge each one:

```python
endings = {}
for case in cases(target, boundaries, before=reset):
    ending = f"{case.result}, left {sorted(bucket.objects)}"
    endings.setdefault(ending, []).append(str(case))
for ending, runs in endings.items():
    print(f"{ending}\n    {len(runs)} runs, such as: {runs[0]}")
```

Put in `ending` all that a run leaves behind. Is what people are told true, given what was left? An ending you would not accept is a bug, and what it breaks is the promise to test.

Some questions the code cannot answer, such as whether a message may arrive twice, or an exception may get out. Ask whoever decides what the code should do, rather than allow it in the test without a word.

### Shapes of promises

Most promises have one of these shapes:

| Promise | How to check it | A bug it finds |
|---|---|---|
| All or nothing | The state is that of a run with nothing failing, or as it was before | Files left by a half-finished job |
| Nothing is left open | In `target`, count what is open and return the count | A stream closed only when it is read to its end |
| Nothing happens twice | Count what arrived for each thing sent | A resend after an answer that was lost |
| It says so when it fails | A result that is not whole says it is not | An error reported as "nothing found" |
| It recovers | After a failure that passes, the result is whole | A retry that skips an item |
| The error tells the cause | The error that gets out is the failure that was put in, or names it | A retry after a lost answer that reports only "already exists" |
| What the code remembers is true | What it keeps, such as a status or a cache, matches what the other side holds | A bucket noted as created before the call that creates it, which failed |

Some habits help:

- **Compare with the run in which nothing fails.** It comes first, so it can say what a whole result is:

  ```python
  runs = cases(target, boundaries, before=reset)
  whole = next(runs).result

  def a_result_is_whole_or_says_what_failed(case):
      assert case.result == whole or case.result.error

  check(runs, a_result_is_whole_or_says_what_failed)
  ```

- **Check both directions.** "Everything marked as uploaded is there" misses an upload that was never marked. Add "everything there is marked".
- **Say how each kind of failure must end.** "The reply is whole, or it ends with a note" is kept by code that retries what it should not. Write a promise for each: `len(case.failed("send")) == 1` is a failure that passed, and more than one is one that stayed. To tell kinds apart, keep the failures in names and look at `case.failure is TIMED_OUT`. The [HTTP example](examples.md#an-http-client-that-retries) does both.
- **Say one promise in each function.** An assertion of several is named after none of them, and the first to break hides the others. [Give each a name and check them together](#check-the-promises).
- **Allow for a lost answer, where nothing can be done about it.** After a failure with `answered=True`, the work may be there or not, and the code cannot know. Allow both only if it can neither check nor undo the work. Code that tells a guest the booking failed can still cancel the room.
- **Leave out runs in which the promise cannot hold, and no others.** If deleting a file is what failed, the file is still there: `if not case.failed("unlink"):`. Leaving out every run with several failures would hide bugs.
- **Read a database through another connection.** The one the code used also sees what it never committed.
- **Do a second go in `target`.** Once a run has ended, the calls are the real ones again. To check that the code recovers when it is run once more, have `target` run it twice.
- **Look at every call that failed.** More than one can. `case.failed_calls` has them all; `case.failure` is only the first.
- **Count the attempts.** `case.calls_to("send")` lists every call to `send`, failed or not. After a refusal that is not to be retried, `len(case.calls_to("send")) == 1`.

## Check the promises

Write each promise as a function, and give them all to `check`. It makes the runs once, and a promise that breaks does not hide the others:

```python
def test_the_backup_when_a_call_fails():
    def the_exit_code_is_true(case):
        assert (case.result == 0) == is_backed_up()

    def a_failed_backup_leaves_no_dump(case):
        if case.result != 0 and not case.failed("unlink"):
            assert not dumps()

    check(
        cases(main, boundaries, before=reset),
        the_exit_code_is_true,
        a_failed_backup_leaves_no_dump,
    )
```

A promise is a function that takes the case and asserts. Its name is the promise, as you would say it. `check` calls each one right after each run, so they can look at what the run left behind, as the body of a loop can.

When some break, the test names them, tells how many runs broke each, and shows the first of those runs:

```text
E   AssertionError: 1 broken, of 2 promises: a failed backup leaves no dump
E   kept: the exit code is true, in 13 runs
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
- **Leave out the runs a promise says nothing about** with `if`, [and no others](#shapes-of-promises). A run counts for a promise when it got to an `assert` in it.
- **A promise that got to none in any run is reported**, as `not checked`. It passed without looking at anything: the failure it is about is not among those listed, its condition is wrong, or it loops over nothing. So is one with an `assert` that no run got to, by the line of that.
- **Say what must hold with `assert`**, rather than with a `pytest.fail` under an `if`. A run in which that is not called does not count. [What else counts.](reference.md#checkruns-promises)
- **To compare with the run in which nothing fails**, take it first: `runs = cases(...)`, `whole = next(runs).result`, then `check(runs, ...)`.
- **To be sure how many runs were made**, compare what `check` returns, the number of runs it was given: `assert check(runs, ...) == 2 * len(FAILURES)`.
- **`pytest.fail`, and a `pytest.raises` in which nothing was raised,** break a promise as an `assert` that fails does.
- **What a promise raises otherwise** ends the test at once, as a mistake in the test does. So does what `cases` raises. Either is shown with the promises broken in the runs before it, as these are often what led to it.
- **A helper of your own named `check`** hides this one in the test file. Give it another name.
- **For a single promise, a loop does as well**: `for case in cases(...): assert ..., case`. It ends at the first run that breaks the promise, unless [each run is a subtest](#see-every-run-that-breaks-a-promise).

**A promise that some parameters of the test cannot reach** is given to `check` for the others only. Otherwise it is reported as `not checked` where there is no file to download:

```python
@pytest.mark.parametrize("files", [[], ["notes.txt"]])
def test_the_reply_when_a_call_fails(files):
    ...
    promises = [the_thread_is_left_with_one_reply]
    if files:
        promises.append(a_download_that_fails_for_good_fails_the_reply)
    check(runs, *promises)
```

Given this way, it is still reported if it stops being reached where there is a file. The same goes for a promise with an `if` and an `else` of which a parameter reaches one: make it two promises.

**What should never happen** is said by an `assert` that every run gets to, as `assert ending(case) != "claimed"`. An `else: assert False` that no run gets to is reported.

**Promises that depend on how the run ended** share one function that names the ending. Each promise is then about one ending, where a loop would have a chain of `if`, `elif`, and `continue`:

```python
def ending(case):
    if case.result != 0:
        return "failed"
    if not is_backed_up():
        return "claimed"
    return "backed up"


def a_failed_backup_leaves_no_dump(case):
    if ending(case) == "failed":
        assert not dumps()


def no_backup_is_claimed_that_is_not_there(case):
    assert ending(case) != "claimed"
```

**Promises that several tests share** come from a function that returns them, given what they look at:

```python
def nothing_is_left_open(slack):
    def no_message_is_left_streaming(case):
        assert not slack.open

    def the_reaction_comes_off(case):
        if not case.failed("reactions_remove"):
            assert not slack.reacted

    return no_message_is_left_streaming, the_reaction_comes_off


check(runs, *nothing_is_left_open(slack), the_reply_is_whole)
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

**To have tasks take turns, let the answers wait.** An answer that awaits nothing gives no other task a turn, so tasks that should overlap run one after the other. Put `await asyncio.sleep(0)` in the methods of the fake. A call that fails returns at once too, unless it is `answered=True` or its `Failure` has an `async def` that waits.

## Test code that can hang

Where a failure can leave the code waiting for something that never comes, set a time limit, and the test fails and names the run rather than hang. In async code, put `async with asyncio.timeout(5):` in `target`. For other code, use [pytest-timeout](https://pypi.org/project/pytest-timeout/), or stop the test with Ctrl-C: both name the run. Each run that hangs waits for the whole limit, so keep it short, and give the code's own time limits a short value in the test.

## Fail what the code does about a failure

After a failure, code does more: it retries, deletes what it made, or posts a note. Those calls can fail too, and after every call has failed alone, `cases` adds the runs in which they do:

- **A call the code tries again** fails on every try, until the code gives up. With the run in which it fails once, that covers a retry that helps and one that does not.
- **A clean-up or a note** fails in each way listed for its boundary. So does what the code does about that, and so on.

There is nothing to ask for. Give those calls boundaries with failures, as any other. Where the code took no new path, the call is failed only in the first way listed, so put the failure that matters most first.

**Calls that have nothing to do with each other** fail together when they are to one boundary, such as searches of several stores in turn. One more run fails all of them, and shows what is said when every search failed. If the code stops when the first fails, that one succeeds and those after it fail. So a promise about `case.failure` alone can break there: look at `case.failed_calls`.

**Calls to different boundaries do not fail together** unless one was made because the other failed. To test what happens when both services are down, have one of them fail in `target` itself. [What else can be missed.](reference.md#casestarget-boundaries--before-real_threadsfalse)

**Code that never gives up** gets through after 100 tries, so the run ends. For code that gives up later than that, lower its number of tries in the test: `pytest -v` tells which calls were let through.

## Read a failing test

A promise that breaks under `check` is told with [the first run that broke it](#check-the-promises). A test that fails in any other way while looking at a case, as in a loop, shows with pytest what happened in that run:

```text
E   footfault: call #2 to subprocess.run(['rsync', 'shop.dump', 'backup:']) failing with exit 23
E   footfault: call #2 was made at backup.py:42 in run
E   footfault:     from backup.py:88 in upload
E   footfault:     from backup.py:120 in main
E   footfault: after that: subprocess.run(['rm', 'shop.dump'])
E   footfault: the target returned 0
```

`on every try` after a failure means that each time the code tried the call again, it failed too, and `after answering` means an `answered` one. In "after that", `(failed)` marks a later call that met a failure too.

Arguments are shown as they are after the run, and cut to fit the line. Do not put real credentials in a test: they would show here.

In a loop under unittest, or for a case kept in a list, give the text yourself. `str(case)` is the first line, and `case.explain()` all of them:

```python
class TestBackup(unittest.TestCase):
    def test_exit_code_is_true(self):
        for case in cases(main, boundaries):
            with self.subTest(str(case)):
                self.assertEqual(case.result == 0, is_backed_up(), case.explain())
```

### When the log is long

What the code logs is captured from every run of the test, so pytest can show far more log than the failing run wrote. `pytest --show-capture=no` leaves it out, and keeps the lines above.

`check` shows the log of the run it tells, so this is for a loop over the cases. To read the log of the failing run there, mark where each run starts:

```python
def reset():
    bucket.objects.clear()
    logging.warning("---- next run")
```

Given as `before=reset`, it leaves the failing run's log after the last mark, since a failed `assert` ends the test. Under `check` the runs go on, so the last mark is the last run's.

## Find the failures no test reaches

An `except` that no test enters is a failure the code prepared for and nobody tried. After the tests ran under coverage, list them:

```text
$ pytest --cov
$ python -m footfault unentered
app/reply.py:212 except TimeoutError, in send_reply
app/store.py:40 except OSError, in Store.save
2 of 31 places that catch a failure were entered by no test.
```

Each line is a place to aim a test at: which outside call raises that, and what the code promises when it does. An `except` counts as entered when any line of what it does ran, in any test.

- **It reads the coverage data of the last run**, `.coverage` in the directory it is run in, or the file given: `python -m footfault unentered path/to/.coverage`. It needs `coverage` installed, as `pytest-cov` brings.
- **A handler that is entered is not thereby checked.** What the code promises there is still for a test to assert.
- **A failure the code does not catch is not listed.** `cases` is what finds those.

## See every run that breaks a promise

`check` goes on after a promise breaks, and tells how many runs broke it. In a loop, an assertion that fails ends the test at the first run that breaks it. With subtests the others run too, and which ones break often tells the cause. `subTest` above does this for unittest; pytest has `subtests` from version 9:

```python
def test_exit_code_is_true(subtests):
    for case in cases(main, boundaries):
        with subtests.test(str(case)):
            assert (case.result == 0) == is_backed_up()
```

Put the `with` in the loop itself. In a helper that yields the cases, it cannot catch what the test raises. What `target` raises still ends the runs: have it catch and return the exception.

## Check that the test can fail

A passing test does not show whether a path was reached. Five checks do:

- **Run pytest with `-v`.** It ends with what each passing test tried. A boundary with `x0` was never failed:

  ```text
  test_backup.py::test_the_exit_code_is_true: 13 runs, failing subprocess.run x9, os.replace x3, Path.unlink x0
  ```

- **Run pytest with `-vv`.** Each promise given to `check` follows, with the runs it was checked on. One about a single failure is checked on few. One meant for most runs that is checked on few leaves too many out:

  ```text
  test_backup.py::test_a_failed_backup_leaves_no_file: 13 runs, failing subprocess.run x9, os.replace x3
      checked on 12 runs: a backup that failed says so
      checked on 1 run: a failed backup leaves no file
  ```

- **Look at what gets failed.** `print(next(cases(target, boundaries)).explain())` lists the calls that are failed, and the boundaries that were not called. One that is called only after a failure, such as a clean-up, is among them, and is failed in the runs after.
- **Look for calls you left out.** The same text lists the files, programs, and connections that the code used and no boundary names. Each can fail too:

  ```text
  not among the boundaries: Path.open('/backups/shop.dump') at backup.py:14 in dump
  not among the boundaries: os.remove('/backups/shop.dump') at backup.py:22 in compress
  ```

  Add those whose failure matters to a promise. Calls that a stand-in answers without going outside are not listed.
- **Break the code on purpose.** Take out a clean-up, catch the wrong exception, report success after the last retry. If the test still passes, it needs another promise or another failure.
