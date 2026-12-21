import asyncio
from typing import Any

import pytest

from oh_my_minicode.agent import build_model


class ProviderError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class FakeClient:
    def __init__(self, failures: list[Exception], response: Any):
        self.failures = failures
        self.response = response
        self.calls = 0

    def completion(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return self.response

    async def acompletion(self, **kwargs: Any) -> Any:
        return self.completion(**kwargs)


@pytest.mark.parametrize(
    "failure",
    [
        ProviderError(408),
        ProviderError(429),
        ProviderError(500),
        ProviderError(599),
        TimeoutError(),
    ],
)
def test_model_retries_only_transient_failures(
    failure: Exception,
    monkeypatch: pytest.MonkeyPatch,
):
    response = {
        "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        "_hidden_params": {"response_cost": 0.01},
    }
    client = FakeClient([failure], response)
    model = build_model("dummy", "session")
    monkeypatch.setattr(model, "client", client)
    sleeps: list[float] = []
    monkeypatch.setattr("oh_my_minicode.agent.time.sleep", sleeps.append)

    assert model.completion_with_retry() is response
    assert client.calls == 2
    assert sleeps == [1]


def test_model_stops_after_finite_retries(monkeypatch: pytest.MonkeyPatch):
    client = FakeClient([ProviderError(503)] * 3, object())
    model = build_model("dummy", "session")
    monkeypatch.setattr(model, "client", client)
    sleeps: list[float] = []
    monkeypatch.setattr("oh_my_minicode.agent.time.sleep", sleeps.append)

    with pytest.raises(ProviderError, match="503"):
        model.completion_with_retry()
    assert client.calls == 3
    assert sleeps == [1, 2]


@pytest.mark.parametrize("status", [400, 401, 403, 413])
def test_model_does_not_retry_permanent_failures(
    status: int,
    monkeypatch: pytest.MonkeyPatch,
):
    client = FakeClient([ProviderError(status)], object())
    model = build_model("dummy", "session")
    monkeypatch.setattr(model, "client", client)
    monkeypatch.setattr(
        "oh_my_minicode.agent.time.sleep",
        lambda _: pytest.fail("permanent error must not be retried"),
    )

    with pytest.raises(ProviderError, match=str(status)):
        model.completion_with_retry()
    assert client.calls == 1


def test_async_model_uses_same_retry_policy(monkeypatch: pytest.MonkeyPatch):
    response = object()
    client = FakeClient([ProviderError(429)], response)
    model = build_model("dummy", "session")
    monkeypatch.setattr(model, "client", client)
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("oh_my_minicode.agent.asyncio.sleep", fake_sleep)

    assert asyncio.run(model.acompletion_with_retry()) is response
    assert client.calls == 2
    assert sleeps == [1]
