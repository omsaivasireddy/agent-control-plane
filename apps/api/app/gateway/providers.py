"""Provider adapters.

``EchoProvider`` is a deterministic offline provider for demos and tests. It is not an LLM;
it exists so the gateway path can run without credentials. ``OpenAICompatibleProvider`` speaks
the ``/chat/completions`` shape used by OpenAI and compatible servers.
"""

from typing import Protocol, runtime_checkable

import httpx

from app.gateway.types import (
    CompletionRequest,
    InvalidProviderRequest,
    ProviderResponse,
    ProviderResponseError,
    TransientProviderError,
)


@runtime_checkable
class Provider(Protocol):
    name: str

    async def complete(self, request: CompletionRequest) -> ProviderResponse: ...

    async def aclose(self) -> None: ...


def _token_estimate(text: str) -> int:
    # A cheap, deterministic approximation. Real token counts come from the provider's usage
    # block; this only keeps the offline provider's accounting non-zero and stable.
    return len(text.split())


class EchoProvider:
    name = "local-echo"

    def __init__(self, *, name: str = "local-echo", model: str = "local-echo") -> None:
        self.name = name
        self._model = model

    async def complete(self, request: CompletionRequest) -> ProviderResponse:
        text = f"echo: {request.prompt}"
        return ProviderResponse(
            text=text,
            model=request.model or self._model,
            input_tokens=_token_estimate(request.prompt),
            output_tokens=_token_estimate(text),
        )

    async def aclose(self) -> None:
        return None


class OpenAICompatibleProvider:
    """Calls ``POST {base_url}/chat/completions`` with a bearer key."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str | None,
        model: str | None,
        timeout_seconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not base_url:
            raise ValueError(f"provider {name!r} needs a base_url")
        self.name = name
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds)
        )

    async def complete(self, request: CompletionRequest) -> ProviderResponse:
        model = request.model or self._model
        if not model:
            raise InvalidProviderRequest(f"{self.name}: no model configured")

        messages: list[dict[str, str]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        payload = {
            "model": model,
            "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise TransientProviderError(f"{self.name}: request timed out") from exc
        except httpx.HTTPError as exc:
            raise TransientProviderError(f"{self.name}: transport error: {exc}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise TransientProviderError(
                f"{self.name}: HTTP {response.status_code}"
            )
        if response.status_code >= 400:
            raise InvalidProviderRequest(
                f"{self.name}: HTTP {response.status_code}: {response.text[:300]}"
            )

        try:
            data = response.json()
            text = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
            input_tokens = int(usage.get("prompt_tokens") or 0)
            output_tokens = int(usage.get("completion_tokens") or 0)
            model_name = str(data.get("model") or model)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderResponseError(
                f"{self.name}: malformed completion response"
            ) from exc

        if not isinstance(text, str):
            raise ProviderResponseError(f"{self.name}: completion text is not a string")
        return ProviderResponse(
            text=text,
            model=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
