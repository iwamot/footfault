"""What goes on around the runs, with what a test gives them failing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from types import ModuleType

import pytest

from footfault import Failure, InconsistentCallsError, Patch, Result, run
from footfault._runs import _RUNNING, _each_run, _Known, _replaced, _Target

LOST = OSError("lost")


class Service:
    """What a test gives to be called, and what the code under test calls."""

    def clear(self) -> None: ...

    def ask(self) -> str:
        return "answer"

    def send(self) -> str:
        return "sent"

    async def send_later(self) -> str:
        return "sent"

    def send_each(self) -> Generator[str]:
        yield "sent"

    async def send_each_later(self) -> AsyncGenerator[str]:
        yield "sent"


def codes(service: Service) -> dict[str, Callable[..., object]]:
    """Code that asks and then sends, for each way there is to send."""

    def plain() -> list[str]:
        asked = service.ask()
        try:
            return [asked, service.send()]
        except TimeoutError:
            return [asked, "timed out"]

    async def later() -> list[str]:
        asked = service.ask()
        try:
            return [asked, await service.send_later()]
        except TimeoutError:
            return [asked, "timed out"]

    def each() -> list[str]:
        asked = service.ask()
        try:
            return [asked, *service.send_each()]
        except TimeoutError:
            return [asked, "timed out"]

    async def each_later() -> list[str]:
        asked = service.ask()
        try:
            return [asked, *[sent async for sent in service.send_each_later()]]
        except TimeoutError:
            return [asked, "timed out"]

    return {
        "send": plain,
        "send_later": later,
        "send_each": each,
        "send_each_later": each_later,
    }


@pytest.mark.parametrize("name", ["send", "send_later", "send_each", "send_each_later"])
def test_the_runs_end_with_what_a_test_gave_them_failing_and_leave_nothing_behind(
    another: ModuleType, name: str
):
    service = Service()
    code = codes(service)[name]

    def given() -> list[object]:
        sends = Patch(getattr(service, name), failures=[Failure(TimeoutError)])
        return [_Target(code, (), {}), [sends], [service.clear], []]

    effects = [LOST, SystemExit(3), asyncio.CancelledError()]
    failures = [another.Failure(each) for each in effects]
    patches = [
        another.Patch(service.clear, failures=failures),
        another.Patch(service.ask, failures=failures),
    ]
    for result in another.run(_each_run, patches, args=given):
        # The next runs could start, and find the calls as they were.
        assert not _RUNNING.locked()
        assert vars(service) == {}
        began = len(result.calls(to=service.clear))
        ended = [each.return_value for each in result.return_value]
        assert (
            ended
            == [["answer", "sent"], *[["answer", "timed out"]] * began][: len(ended)]
        )
        if not result.failures():
            assert result.raised is None
            # Once with no call failing, and once for each step that can fail.
            assert len(ended) == began == (3 if "each" in name else 2)
            continue
        assert len(ended) == began - 1
        effect = result.failures()[0].effect
        if ended and result.failed_calls(to=service.ask):
            # The code went another way than in the run with no call failing.
            assert isinstance(result.raised, InconsistentCallsError)
            assert result.raised.__cause__ is effect
        else:
            assert result.raised is effect


class Proxy:
    """Stands in front of what it keeps, and passes on all it is asked."""

    def __init__(self, **kept: Callable[..., object]) -> None:
        vars(self)["kept"] = kept

    def __getattr__(self, name: str) -> Callable[..., object]:
        try:
            return vars(self)["kept"][name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: object) -> None:
        vars(self)["kept"][name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del vars(self)["kept"][name]
        except KeyError:
            raise AttributeError(name) from None


def test_every_owner_gets_its_call_back_but_one_that_refuses_it():
    held: list[tuple[Proxy, object]] = []
    ran: list[bool] = []

    def given() -> list[object]:
        held[:] = []
        for _ in range(3):

            def post() -> None: ...

            held.append((Proxy(post=post), post))
        return [[Patch(proxy.post) for proxy, _ in held]]

    def replaced(patches: list[Patch]) -> None:
        places = [
            _Known(patch, proxy, "post", is_home=True)
            for patch, (proxy, _) in zip(patches, held, strict=True)
        ]
        with _replaced(patches, Result(), places):
            assert not any(kept(proxy) is post for proxy, post in held)
            ran.append(True)

    def kept(proxy: Proxy) -> object:
        return vars(proxy)["kept"].get("post")

    failures = [Failure(LOST), Failure(SystemExit(3))]
    patches = [
        Patch(Proxy.__getattr__, failures=failures),
        Patch(Proxy.__setattr__, failures=failures),
        Patch(Proxy.__delattr__, failures=failures),
    ]
    for result in run(replaced, patches, args=given, reset=[ran]):
        refused = [id(call.args[0]) for call in result.failed_calls()]
        for proxy, post in held:
            assert kept(proxy) is post or id(proxy) in refused
        if not refused:
            assert result.raised is None
            assert ran
            continue
        assert result.raised is result.failures()[0].effect
        if not ran and len(refused) == 1:
            # It refused the stand-in, and not what it held before.
            assert all(kept(proxy) is post for proxy, post in held)
