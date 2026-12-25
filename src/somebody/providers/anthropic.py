"""Anthropic Messages API provider with static prefix prompt caching and multimodal support."""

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


class AnthropicProvider(BaseProvider):
    """Calls Anthropic /v1/messages with optional ephemeral cache_control on the static corpus prefix."""

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        if not self.spec.api_key:
            raise ProviderError(f"Provider '{self.name}' missing api_key")
        model = self.spec.model or "claude-sonnet-4-20250514"
        base_url = (self.spec.base_url or "https://api.anthropic.com").rstrip("/")
        url = f"{base_url}/v1/messages"

        system_block: dict[str, Any] = {"type": "text", "text": request.prompt.static_prefix}
        if self.spec.enable_prompt_cache:
            system_block["cache_control"] = {"type": "ephemeral"}

        user_blocks: list[dict[str, Any]] = []
        if self.spec.supports_vision and request.images:
            for img in request.images:
                if img.data is None:
                    continue
                user_blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img.mime_type,
                            "data": base64.b64encode(img.data).decode("ascii"),
                        },
                    }
                )
        user_blocks.append({"type": "text", "text": request.prompt.dynamic_suffix})

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": self.spec.max_tokens,
            "temperature": self.spec.temperature,
            "system": [system_block],
            "messages": [{"role": "user", "content": user_blocks}],
        }
        if self.spec.extra_body:
            payload.update(self.spec.extra_body)

        headers = {
            "x-api-key": self.spec.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.spec.timeout_seconds) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Anthropic provider '{self.name}' timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Anthropic provider '{self.name}' HTTP error: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 429 or is_quota_error_text(resp.text):
            retry_header = resp.headers.get("retry-after", "")
            retry_secs = parse_retry_after_seconds(
                f"retry-after: {retry_header} {resp.text}",
                max_cooldown_seconds=self.spec.max_cooldown_seconds,
            )
            raise QuotaExceededError(
                f"Anthropic provider '{self.name}' quota exceeded (HTTP {resp.status_code})",
                retry_after_seconds=retry_secs,
                bucket=self.quota_bucket,
            )
        if resp.status_code >= 400:
            raise ProviderError(f"Anthropic provider '{self.name}' HTTP {resp.status_code}: {resp.text[:300]}")

        try:
            data = resp.json()
            text = "".join(
                str(block.get("text", ""))
                for block in data.get("content", [])
                if isinstance(block, dict) and block.get("type") == "text"
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"Anthropic provider '{self.name}' malformed response: {exc}") from exc

        if not text.strip():
            raise ProviderError(f"Anthropic provider '{self.name}' returned empty content")

        return ProviderResponse(text=text, provider_name=self.name, latency_ms=latency_ms)
