# How to write a test with footfault

footfault runs your code once with nothing failing, then once for each outside call it made and each way that call can fail. After every run, your test checks a promise: something the code must keep whatever fails.

Such a test finds a bug when a run goes down the path the bug is on, and a promise breaks there. Most tests that miss a bug have a promise that is too weak, so start with the promises. Take the steps in order.

## 1. Write down the promises

Do this before any test code. Read the code under test and what is written about it, and note each promise as one sentence. Most are already there:

| Where to look | The promise |
|---|---|
| What the code tells people: a return value, an exit code, a message | It is true in every run that says it |
| Docstrings, comments, and the README | What they say holds in every run |
| What the code opens, locks, holds, or marks | It is closed, released, or taken off in the end |
| What it sends, charges, or posts | It does not happen twice, even when an answer is lost |
| Several things written one after another | All of them are there, or none |
| A result it reads and returns | A result that is not whole says so |

Some questions the code cannot answer, such as whether a message may arrive twice. Ask whoever decides what the code should do. Do not allow it in the test without a word.

## 2. Name the outside calls

`Boundary(owner, name)` replaces `owner.name` during each run. The owner is where the code looks the call up: `Boundary(subprocess, "run")` for `subprocess.run(...)`, `Boundary(app, "run")` for `from subprocess import run` in `app.py`, `Boundary(client, "send")` for a client the test passes in.

- A call that only returns something gets `answer=`, a function that takes the call's arguments.
- A service that remembers things gets a fake that remembers them too. Its methods are the boundaries, with no `answer`, and `before=restores(fake)` puts it back ahead of each run.

## 3. Choose the failures

List what the library really raises and what the service really answers with: `raises(TimeoutError)`, `raises(lambda: httpx.ReadTimeout("timed out"))`, `returns("exit 1", lambda: subprocess.CompletedProcess([], 1, "", "boom"))`. Then add:

- `answered=True` for a call that changes something: the work is done, and only the answer is lost. This is where things happen twice or are left behind.
- `when=` for a failure that cannot happen as things stand, such as a bank declining a charge it has already taken: `raises(Declined, when=lambda guest, amount, key: key not in bank.charges)`. It is called with the arguments of each call, as the call is made, so it can look at the fake.

## 4. Write each promise as a function, and check them all

```python
from footfault import Boundary, cases, check, raises, restores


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


FAILURES = [
    raises(TimeoutError),
    raises(TimeoutError, answered=True),
]


def test_a_report_is_stored_whole_or_not_at_all():
    store = Store()
    boundaries = [Boundary(store, "put", failures=FAILURES)]

    def true_means_both_are_stored(case):
        if case.result:
            assert sorted(store.objects) == ["index", "report"]

    def false_means_neither_is_stored(case):
        if not case.result:
            assert store.objects == {}

    check(
        cases(lambda: save_report(store), boundaries, before=restores(store)),
        true_means_both_are_stored,
        false_means_neither_is_stored,
    )
```

- A promise is a function that takes `case` and asserts, named after what it promises. `check` calls each after every run. A failing test names the promises that broke, and tells the first run that broke each.
- Assert on `case.result`, which is what the target returned, and on what the run left behind.
- Leave out the runs a promise says nothing about with `if`, and only those: a promise is reported as not checked when no run gets to one of its `assert`s. So use `assert`, not `pytest.fail` under an `if`. One that some parameters of the test cannot reach is given to `check` for the others only.
- An exception the target lets out ends the test. Where raising is right, catch it in the target and return it.
- `case.failed("delete")` is the calls to `delete` that failed, and `len(case.calls_to("put"))` counts the calls to `put`, failed or not.
- `check` returns how many runs there were, to compare with how many the test is to make.
- For a single promise, a loop does as well: `for case in cases(...): assert ..., case`.

The calls the code makes only after a failure, such as retries, clean-ups, and error reports, are failed too. A call the code tries again fails once in one run, and until the code gives up in another: `len(case.failed("put")) > 1` tells the second. Where the code makes several calls to one boundary and goes on after one fails, one more run fails all of them. Look at every call in `case.failed_calls`, not at `case.failure` alone. Make the wait between tries short in the test.

## 5. Check that the test can fail

A test that passes may have reached nothing. Do all three:

- Run `pytest -v`. It ends with how many runs each test made and what they failed. A boundary with `x0` was never failed. With `-vv`, each promise follows with the runs it was checked on: one meant for most runs that is checked on few leaves too many out.
- Run `print(next(cases(target, boundaries)).explain())`. It lists the calls that get failed, and the files, programs, and connections the code used that no boundary names. Add those whose failure matters to a promise.
- Break the code on purpose, one place at a time: take out a clean-up, catch the wrong exception, report success after the last retry. If the test still passes, it needs another promise or another failure. Put the code back.

## More

- Whole tests to start from: https://github.com/iwamot/footfault/blob/main/docs/examples.md
- Choosing failures and promises, async code, reading a failing test: https://github.com/iwamot/footfault/blob/main/docs/writing-tests.md
- Owners, streams, threads, `NoBoundaryCalled`, `RunsDiffer`: https://github.com/iwamot/footfault/blob/main/docs/boundaries.md
- Every argument and attribute: https://github.com/iwamot/footfault/blob/main/docs/reference.md
