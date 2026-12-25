"""OpenAI-compatible Chat Completions provider with multimodal & reasoning support."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx

from somebody.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    QuotaExceededError,
)
from somebody.providers.quota import is_quota_error_text, parse_retry_after_seconds


class OpenAICompatProvider(BaseProvider):
    """Calls any OpenAI-compatible /chat/completions endpoint."""

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        if not self.spec.api_key:
            raise ProviderError(f"Provider '{self.name}' missing api_key")
        if not self.spec.model:
            raise ProviderError(f"Provider '{self.name}' missing model")

        base_url = (self.spec.base_url or "https://api.openai.com/v1").rstrip("/")
        url = f"{base_url}/chat/completions"

        user_content: Any
        if self.spec.supports_vision and request.images:
            parts: list[dict[str, Any]] = [{"type": "text", "text": request.prompt.dynamic_suffix}]
            for img in request.images:
                if img.data is None:
                    continue
                b64 = base64.b64encode(img.data).decode("ascii")
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{b64}"},
                    }
                )
            user_content = parts
        else:
            user_content = request.prompt.dynamic_suffix

        payload: dict[str, Any] = {
            "model": self.spec.model,
            "messages": [
                {"role": "system", "content": request.prompt.static_prefix},
                {"role": "user", "content": user_content},
            ],
            "temperature": self.spec.temperature,
            "max_tokens": self.spec.max_tokens,
        }
        if self.spec.extra_body:
            payload.update(self.spec.extra_body)

        headers = {
            "Authorization": f"Bearer {self.spec.api_key}",
            "Content-Type": "application/json",
        }

        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.spec.timeout_seconds) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Provider '{self.name}' timed out after {self.spec.timeout_seconds}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Provider '{self.name}' HTTP error: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 429 or is_quota_error_text(resp.text):
            retry_header = resp.headers.get("retry-after", "")
            retry_secs = parse_retry_after_seconds(
                f"retry-after: {retry_header} {resp.text}",
                max_cooldown_seconds=self.spec.max_cooldown_seconds,
            )
            raise QuotaExceededError(
                f"Provider '{self.name}' quota exceeded (HTTP {resp.status_code})",
                retry_after_seconds=retry_secs,
                bucket=self.quota_bucket,
            )
        if resp.status_code >= 400:
            raise ProviderError(f"Provider '{self.name}' returned HTTP {resp.status_code}: {resp.text[:300]}")

        try:
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"Provider '{self.name}' malformed response payload: {exc}") from exc

        if not isinstance(text, str) or not text.strip():
            raise ProviderError(f"Provider '{self.name}' returned empty content")

        return ProviderResponse(text=text, provider_name=self.name, latency_ms=latency_ms)
