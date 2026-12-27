# Examples

Each is a whole file: save it, and run it with pytest. In each, an assertion is a function named after what must hold, and `check` calls them all after every run.

- [An HTTP client that retries](#an-http-client-that-retries)
- [A script that runs programs and writes files](#a-script-that-runs-programs-and-writes-files) (with unittest)
- [An async bot that streams an answer](#an-async-bot-that-streams-an-answer)

## An HTTP client that retries

The service is a class with a method for each thing it does, behind `httpx.MockTransport`. The client's own code all runs, and each method is patched on its own.

A page that cannot be read is tried again, so each outage fails it once in one run, and on every try in another. The assertions say what holds when an outage passes, and what holds when it stays.

```python
import httpx

from footfault import Failure, Patch, check, run


class ListFailed(Exception):
    """The list could not be read to its end."""


def read_page(client, number):
    """Read one page, in up to three tries."""
    for _ in range(3):
        try:
            answer = client.get("/items", params={"page": number})
        except httpx.TransportError:
            continue
        if answer.status_code == 200:
            return answer.json()
        if answer.status_code < 500:
            break
    raise ListFailed(f"page {number}")


def read_all(client):
    """Read every item of the list, page by page."""
    items = []
    number = 1
    while number is not None:
        page = read_page(client, number)
        items += page["items"]
        number = page["next"]
    return items


class Shop:
    """What the service does, in memory."""

    pages = {1: ["tea", "milk"], 2: ["rice"]}

    def list_items(self, number):
        following = number + 1 if number + 1 in self.pages else None
        return httpx.Response(
            200, json={"items": self.pages[number], "next": following}
        )

    def handle(self, request):
        # A service with more to do picks the method by request.url.path here.
        return self.list_items(int(request.url.params["page"]))


shop = Shop()
client = httpx.Client(
    transport=httpx.MockTransport(shop.handle), base_url="https://shop.test"
)


def target():
    try:
        return read_all(client)
    except ListFailed as error:
        return error


REFUSED = Failure(httpx.Response(400), label="400")
OUTAGES = [
    Failure(httpx.ConnectError("refused")),
    Failure(httpx.ReadTimeout("timed out")),
    Failure(httpx.Response(503), label="503"),
]


def test_the_list_is_whole_or_said_to_have_failed():
    listing = Patch(shop.list_items, failures=[*OUTAGES, REFUSED])

    def a_list_is_whole(result):
        if not isinstance(result.return_value, ListFailed):
            assert result.return_value == ["tea", "milk", "rice"]

    def an_outage_that_passes_does_no_harm(result):
        if len(result.failures()) == 1 and result.failures()[0] in OUTAGES:
            assert not isinstance(result.return_value, ListFailed)

    def an_outage_that_stays_is_told(result):
        if len(result.failures()) > 1:
            assert isinstance(result.return_value, ListFailed)

    def a_refusal_is_told_and_not_tried_again(result):
        if REFUSED in result.failures():
            assert isinstance(result.return_value, ListFailed)
            assert result.failures() == [REFUSED]

    check(
        run(target, [listing]),
        a_list_is_whole,
        an_outage_that_passes_does_no_harm,
        an_outage_that_stays_is_told,
        a_refusal_is_told_and_not_tried_again,
    )
```

## A script that runs programs and writes files

`subprocess.run` is answered by a function that stands for every program, and `when` says which program a failure is of. The files are real, in a temporary directory. `check` needs no pytest: a broken assertion is an `AssertionError`, which unittest reports as a failure.

```python
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from footfault import Failure, Patch, check, run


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
    return Failure(subprocess.CalledProcessError(status, "program"))


def half_written(path, text):
    with open(path, "w") as file:
        file.write(text[: len(text) // 2])
    raise OSError("No space left on device")


RUN = Patch(
    subprocess.run,
    fake=programs,
    failures=[
        exits(1),
        Failure(FileNotFoundError),
        Failure(subprocess.TimeoutExpired("rsync", 600), when=runs("rsync")),
    ],
)
WRITE = Patch(Path.write_text, failures=[Failure(half_written)])
REPLACE = Patch(os.replace, failures=[Failure(PermissionError)])


class TestBackUp(unittest.TestCase):
    def test_the_exit_code_and_the_note_are_true_and_no_dump_is_left(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            latest = folder / "latest.json"

            def prepare():
                uploaded.clear()
                latest.write_text('{"dump": "older"}')

            def target():
                return back_up(folder)

            def noted():
                return json.loads(latest.read_text())["dump"]

            def exit_code_0_means_uploaded_and_noted_and_no_other_does(result):
                done = noted() == "shop.dump" and uploaded == ["shop.dump"]
                assert (result.return_value == 0) == done

            def the_note_names_a_backup_that_was_uploaded(result):
                assert noted() in ["older", *uploaded]

            def no_dump_is_left_in_the_folder(result):
                assert not (folder / "shop.dump").exists()

            check(
                run(target, [RUN, WRITE, REPLACE], reset=[prepare]),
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

from footfault import Failure, Patch, check, run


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
    patches = [
        Patch(model.answer, failures=[Failure(ConnectionError)]),
        Patch(chat.update, failures=[Failure(ConnectionError)]),
        # The first post is not tested here: without it, there is no reply.
        Patch(chat.post),
    ]

    async def target():
        async with asyncio.timeout(5):
            await reply(model, chat, "What is it?")
        return model.open

    def the_user_sees_the_whole_answer_or_that_it_broke_off(result):
        whole = chat.messages == ["It is tea."]
        assert whole or chat.messages[-1].endswith("[broken off]")

    def the_stream_of_the_answer_is_closed(result):
        assert result.return_value == 0

    check(
        run(target, patches, reset=[model, chat]),
        the_user_sees_the_whole_answer_or_that_it_broke_off,
        the_stream_of_the_answer_is_closed,
    )
```
