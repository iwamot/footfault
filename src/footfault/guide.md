# How to write a test with footfault

footfault runs your code once with nothing failing, then once for each outside call it made and each way that call can fail. After every run, your test checks what the code promises: something it must keep whatever fails.

Such a test finds a bug when a run goes down the path the bug is on, and an assertion breaks there. Most tests that miss a bug assert too little, so start with what the code promises. Take the steps in order.

## 1. Write down the promises

Do this before any test code. Read the code under test and what is written about it, and note each promise as one sentence. Most are already there:

| Where to look | The promise |
|---|---|
| What the code tells people: a return value, an exit code, a message | It is true in every run that says it |
| Docstrings, comments, and the README | What they say holds in every run |
| What the code opens, locks, holds, or marks | It is closed, released, or taken off in the end |
| What it sends, charges, or posts | It does not happen twice |
| Several things written one after another | All of them are there, or none |
| A result it reads and returns | A result that is not whole says so |

Some questions the code cannot answer, such as whether a message may arrive twice. Ask whoever decides what the code should do. Do not allow it in the test without a word.

## 2. Name the outside calls

`Patch(function)` replaces a function or a method during each run, however the code imports it: `Patch(subprocess.run)`, `Patch(client.send)` for a client the test passes in, `Patch(Client.send)` for the clients the code makes.

- A call that only returns something gets `fake=`, a function that takes the call's arguments.
- A service that remembers things gets a fake that remembers them too. Patch its methods, which then answer themselves, and `reset=[fake]` puts it back ahead of each run. For a cache or a file, add a function that resets it: `reset=[fake, lookup.cache_clear]`.

## 3. Choose the failures

List what the library really raises and what the service really answers with: `Failure(TimeoutError)`, `Failure(httpx.ReadTimeout("timed out"))`, `Failure(subprocess.CompletedProcess([], 1, "", "boom"), label="exit 1")`.

Add `when=` to a failure that cannot happen as things stand, such as a bank declining a charge it has already taken: `Failure(Declined, when=lambda guest, amount, key: key not in bank.charges)`. It is called with the arguments of each call, as the call is made, so it can look at the fake.

## 4. Write each promise as an assertion, and check them all

```python
from footfault import Failure, Patch, check, run


class Store:
    """A fake of the service, which remembers what it is given."""

    def __init__(self):
        self.objects = {}

    def put(self, name, body):
        self.objects[name] = body

    def delete(self, name):
        self.objects.pop(name, None)


def save_report(store):
    """Store the report and its index. True means both are stored, False neither."""
    tried = []
    try:
        for name in ("report", "index"):
            tried.append(name)
            store.put(name, b"...")
    except OSError:
        for name in tried:
            store.delete(name)
        return False
    return True


def test_a_report_is_stored_whole_or_not_at_all():
    store = Store()
    patches = [Patch(store.put, failures=[Failure(TimeoutError)])]

    def true_means_both_are_stored(result):
        if result.return_value:
            assert sorted(store.objects) == ["index", "report"]

    def false_means_neither_is_stored(result):
        if not result.return_value:
            assert store.objects == {}

    check(
        run(save_report, args=[store], patches=patches, reset=[store]),
        true_means_both_are_stored,
        false_means_neither_is_stored,
    )
```

- An assertion is a function that takes `result` and asserts, named after what must hold. `check` calls each after every run. A failing test names the assertions that broke, and tells the first run that broke each.
- The target is the function under test. `args` and `kwargs` are what to call it with. Where a run uses an argument up, such as a message half sent, give `args` or `kwargs` a function, async or not, that makes the list or the dict anew for every run.
- Assert on `result.return_value`, which is what the target returned, on `result.raised`, which is what it raised or `None`, and on what the run left behind.
- Leave out the runs an assertion says nothing about with `if`, and only those: an assertion is reported as not checked when no run gets to one of its `assert`s. So use `assert`, not `pytest.fail` under an `if`. One that some parameters of the test cannot reach is given to `check` for the others only.
- An exception the target raises ends the test unless it looks at it. Where raising is right, say so: `assert isinstance(result.raised, OSError)`.
- `result.failed_calls(to=store.delete)` is the calls to `delete` that failed, and `len(result.calls(to=store.put))` counts the calls to `put`, failed or not.
- `check` returns how many runs there were, to compare with how many the test is to make.
- For a single assertion, a loop does as well: `for result in run(...): assert ..., result`.

The calls the code makes only after a failure, such as retries, clean-ups, and error reports, are failed too. A call the code tries again fails once in one run, and until the code gives up in another: `len(result.failed_calls(to=store.put)) > 1` tells the second. Where the code makes several calls to one patched function and goes on after one fails, one more run fails all of them. Look at all of `result.failures()`, not at the first alone. Make the wait between tries short in the test.

## 5. Check that the test can fail

A test that passes may have reached nothing. Do all three:

- Run `pytest -v`. It ends with how many runs each test made and what they failed. A patch with `x0` was never failed. With `-vv`, each assertion follows with the runs it was checked on: one meant for most runs that is checked on few leaves too many out.
- Run `print(next(run(target, patches)).explain())`. It lists the calls that get failed, and the files, programs, and connections the code used that no patch names. Add those whose failure matters to an assertion.
- Break the code on purpose, one place at a time: take out a clean-up, catch the wrong exception, report success after the last retry. If the test still passes, it needs another assertion or another failure. Put the code back.

## More

- Whole tests to start from: https://github.com/iwamot/footfault/blob/main/docs/examples.md
- Choosing failures and assertions, async code, reading a failing test: https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md
- Streams, threads, `NoCallToFailError`, `InconsistentCallsError`: https://github.com/iwamot/footfault/blob/main/docs/patches.md
- Every argument and attribute: https://github.com/iwamot/footfault/blob/main/docs/reference.md
