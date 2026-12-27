# Examples

Each is a whole file: save it, and run it with pytest. In each, a promise is a function named after what it promises, and `check` calls them all after every run.

- [An HTTP client that retries](#an-http-client-that-retries)
- [A script that runs programs and writes files](#a-script-that-runs-programs-and-writes-files) (with unittest)
- [An async bot that streams an answer](#an-async-bot-that-streams-an-answer)

## An HTTP client that retries

The service is a class with a method for each thing it does, behind `httpx.MockTransport`. The client's own code all runs, and each method is a boundary of its own.

A call that fails is tried again, so each outage fails it once in one run, and on every try in another. The promises say what holds when an outage passes, and what holds when it stays. In one of the outages the order is placed, and only the answer is missing: that failure is [written by hand](writing-tests.md#write-a-failure-of-your-own).

```python
import json

import httpx

from footfault import Boundary, Failure, cases, check, raises, returns


class OrderFailed(Exception):
    """The order was not placed."""


class OrderUncertain(OrderFailed):
    """The order may have been placed."""


def place(client, key, item):
    """Place an order, in up to three tries. The key makes them count once."""
    lost = False
    for _ in range(3):
        try:
            answer = client.post("/orders", json={"key": key, "item": item})
        except httpx.ConnectError:
            continue
        except httpx.TransportError:
            lost = True
            continue
        if answer.status_code == 201:
            return answer.json()["id"]
        if answer.status_code < 500:
            break
    raise OrderUncertain if lost else OrderFailed


class Shop:
    """What the service does, in memory."""

    def __init__(self):
        self.orders = {}

    def create(self, key, item):
        self.orders.setdefault(key, item)
        return httpx.Response(201, json={"id": key})

    def handle(self, request):
        # A service with more to do picks the method by request.url.path here.
        return self.create(**json.loads(request.content))


shop = Shop()
client = httpx.Client(
    transport=httpx.MockTransport(shop.handle), base_url="https://shop.test"
)


def order():
    try:
        return place(client, "k1", "tea")
    except OrderFailed as error:
        return error


# Got before the runs replace it.
create = shop.create


def placed_with_no_answer(**order):
    create(**order)
    raise httpx.ReadTimeout("timed out")


REFUSED = returns("400", lambda: httpx.Response(400))
OUTAGES = [
    raises(lambda: httpx.ConnectError("refused")),
    Failure("placed, with no answer", placed_with_no_answer),
    returns("503", lambda: httpx.Response(503)),
]


def test_an_order_gets_through_or_says_whether_it_may_have_been_placed():
    creating = Boundary(shop, "create", failures=[*OUTAGES, REFUSED])

    def passed(case):
        return case.failure is not REFUSED and len(case.failed("create")) == 1

    def the_shop_never_holds_another_order(case):
        assert shop.orders in ({}, {"k1": "tea"})

    def an_outage_that_passes_leaves_the_caller_with_the_order(case):
        if passed(case):
            assert case.result == "k1"

    def an_order_the_caller_has_is_held_by_the_shop(case):
        if case.result == "k1":
            assert shop.orders == {"k1": "tea"}

    def a_failure_that_stays_fails_the_order(case):
        if case.failure is not None and not passed(case):
            assert isinstance(case.result, OrderFailed)

    def an_order_that_failed_but_is_held_is_said_to_be_uncertain(case):
        if case.result != "k1" and shop.orders:
            assert isinstance(case.result, OrderUncertain)

    check(
        cases(order, [creating], before=shop.orders.clear),
        the_shop_never_holds_another_order,
        an_outage_that_passes_leaves_the_caller_with_the_order,
        an_order_the_caller_has_is_held_by_the_shop,
        a_failure_that_stays_fails_the_order,
        an_order_that_failed_but_is_held_is_said_to_be_uncertain,
    )
```

## A script that runs programs and writes files

`subprocess.run` is answered by a function that stands for every program, and `when` says which program a failure is of. The files are real, in a temporary directory. `check` needs no pytest: a broken promise is an `AssertionError`, which unittest reports as a failure.

```python
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from footfault import Boundary, Failure, cases, check, raises, returns


def back_up(folder):
    """Dump the database, upload it, and note it as the latest backup.

    Returns 0 when that is done, and 1 when it is not."""
    dump = folder / "shop.dump"
    latest = folder / "latest.json"
    try:
        subprocess.run(["pg_dump", "-f", dump, "shop"], check=True, timeout=600)
        subprocess.run(["rsync", dump, "backup:"], check=True, timeout=600)
        written = folder / "latest.json.new"
        written.write_text(json.dumps({"dump": dump.name}))
        os.replace(written, latest)
    except (OSError, subprocess.SubprocessError):
        return 1
    finally:
        dump.unlink(missing_ok=True)
    return 0


uploaded = []


def programs(args, **kwargs):
    if args[0] == "pg_dump":
        args[2].write_text("the dump")
    if args[0] == "rsync":
        uploaded.append(args[1].name)
    return subprocess.CompletedProcess(args, 0)


def runs(program):
    return lambda args, **kwargs: args[0] == program


def exits(status):
    # What `check=True` makes of it.
    return raises(lambda: subprocess.CalledProcessError(status, "program"))


def half_written(path, text):
    with open(path, "w") as file:
        file.write(text[: len(text) // 2])
    raise OSError("No space left on device")


RUN = Boundary(
    subprocess,
    "run",
    answer=programs,
    failures=[
        exits(1),
        raises(FileNotFoundError),
        raises(lambda: subprocess.TimeoutExpired("rsync", 600), when=runs("rsync")),
    ],
)
WRITE = Boundary(Path, "write_text", failures=[Failure("half written", half_written)])
REPLACE = Boundary(os, "replace", failures=[raises(PermissionError)])


class TestBackUp(unittest.TestCase):
    def test_the_exit_code_and_the_note_are_true_and_no_dump_is_left(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            latest = folder / "latest.json"

            def reset():
                uploaded.clear()
                latest.write_text('{"dump": "older"}')

            def target():
                return back_up(folder)

            def noted():
                return json.loads(latest.read_text())["dump"]

            def exit_code_0_means_uploaded_and_noted_and_no_other_does(case):
                done = noted() == "shop.dump" and uploaded == ["shop.dump"]
                assert (case.result == 0) == done

            def the_note_names_a_backup_that_was_uploaded(case):
                assert noted() in ["older", *uploaded]

            def no_dump_is_left_in_the_folder(case):
                assert not (folder / "shop.dump").exists()

            check(
                cases(target, [RUN, WRITE, REPLACE], before=reset),
                exit_code_0_means_uploaded_and_noted_and_no_other_does,
                the_note_names_a_backup_that_was_uploaded,
                no_dump_is_left_in_the_folder,
            )


if __name__ == "__main__":
    unittest.main()
```

## An async bot that streams an answer

The model's answer is a stream, which fails at each item. What is still open is counted in `target`, as the event loop closes what is left when it ends. The message that tells the user about a failure is failed as well.

```python
import asyncio
from contextlib import aclosing

from footfault import Boundary, cases, check, raises, restores


async def reply(model, chat, question):
    """Post the answer as it comes. If it breaks off, say so under it."""
    message = await chat.post("...")
    text = ""
    try:
        async with aclosing(model.answer(question)) as parts:
            async for part in parts:
                text += part
                await chat.update(message, text)
    except ConnectionError:
        try:
            await chat.update(message, f"{text} [broken off]")
        except ConnectionError:
            await chat.post("[broken off]")


class Model:
    def __init__(self):
        self.open = 0

    async def answer(self, question):
        self.open += 1
        try:
            for part in ("It ", "is ", "tea."):
                yield part
        finally:
            self.open -= 1


class Chat:
    def __init__(self):
        self.messages = []

    async def post(self, text):
        self.messages.append(text)
        return len(self.messages) - 1

    async def update(self, message, text):
        self.messages[message] = text


def test_a_reply_ends_whole_or_marked_and_leaves_no_stream_open():
    model, chat = Model(), Chat()
    boundaries = [
        Boundary(model, "answer", failures=[raises(ConnectionError)]),
        Boundary(chat, "update", failures=[raises(ConnectionError)]),
        # The first post is not tested here: without it, there is no reply.
        Boundary(chat, "post"),
    ]

    async def target():
        async with asyncio.timeout(5):
            await reply(model, chat, "What is it?")
        return model.open

    def the_user_sees_the_whole_answer_or_that_it_broke_off(case):
        whole = chat.messages == ["It is tea."]
        assert whole or chat.messages[-1].endswith("[broken off]")

    def the_stream_of_the_answer_is_closed(case):
        assert case.result == 0

    before = restores(model, chat)
    check(
        cases(target, boundaries, before=before),
        the_user_sees_the_whole_answer_or_that_it_broke_off,
        the_stream_of_the_answer_is_closed,
    )
```
