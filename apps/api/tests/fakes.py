"""Test doubles for the LLM gateway.

Not collected as tests. Kept here so the gateway unit tests and the handler tests exercise the
same provider behaviour.
"""

from app.gateway.types import ProviderResponse


class FakeProvider:
    def __init__(self, name: str, outcomes: list[object]) -> None:
        self.name = name
        self._outcomes = list(outcomes)
        self.calls = 0
        self.closed = False

    async def complete(self, request):
        self.calls += 1
        if not self._outcomes:
            raise AssertionError(f"{self.name} received an unexpected call")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


def completion(
    *,
    text: str = "hello",
    model: str = "test-model",
    input_tokens: int = 10,
    output_tokens: int = 5,
) -> ProviderResponse:
    return ProviderResponse(
        text=text,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
