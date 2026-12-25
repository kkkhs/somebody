"""Gemini provider supporting both REST API and vertex-gemini CLI execution."""

from __future__ import annotations

import asyncio
import base64
import tempfile
import time
from pathlib import Path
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

# Linux MAX_ARG_STRLEN is 128 KiB per argv element; keep system arg well below that limit.
_MAX_CLI_SYSTEM_ARG_BYTES = 96 * 1024


def _ext_for_mime(mime_type: str) -> str:
    lower = (mime_type or "").lower()
    if "jpeg" in lower or "jpg" in lower:
        return ".jpg"
    if "gif" in lower:
        return ".gif"
    if "webp" in lower:
        return ".webp"
    return ".png"


def _has_any_flag(cmd: list[str], flags: tuple[str, ...]) -> bool:
    for arg in cmd:
        if arg in flags:
            return True
        if any(arg.startswith(f"{flag}=") for flag in flags if flag.startswith("--")):
            return True
    return False


class GeminiProvider(BaseProvider):
    """Supports Gemini REST generateContent API (`mode=api`) and CLI wrapper (`mode=vertex_cli`)."""

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        if self.spec.mode == "vertex_cli":
            return await self._generate_via_cli(request)
        return await self._generate_via_api(request)

    async def _generate_via_api(self, request: ProviderRequest) -> ProviderResponse:
        if not self.spec.api_key:
            raise ProviderError(f"Provider '{self.name}' missing api_key")
        model = self.spec.model or "gemini-2.5-pro"
        base_url = (self.spec.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        url = f"{base_url}/models/{model}:generateContent"

        user_parts: list[dict[str, Any]] = [{"text": request.prompt.dynamic_suffix}]
        if self.spec.supports_vision and request.images:
            for img in request.images:
                if img.data is None:
                    continue
                user_parts.append(
                    {
                        "inline_data": {
                            "mime_type": img.mime_type,
                            "data": base64.b64encode(img.data).decode("ascii"),
                        }
                    }
                )

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": request.prompt.static_prefix}]},
            "contents": [{"role": "user", "parts": user_parts}],
            "generationConfig": {
                "temperature": self.spec.temperature,
                "maxOutputTokens": self.spec.max_tokens,
            },
        }
        if self.spec.extra_body:
            payload.update(self.spec.extra_body)

        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.spec.timeout_seconds) as client:
                resp = await client.post(
                    url,
                    params={"key": self.spec.api_key},
                    json=payload,
                    headers={"Content-Type": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Gemini provider '{self.name}' timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Gemini provider '{self.name}' HTTP error: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 429 or is_quota_error_text(resp.text):
            retry_secs = parse_retry_after_seconds(
                resp.text, max_cooldown_seconds=self.spec.max_cooldown_seconds
            )
            raise QuotaExceededError(
                f"Gemini provider '{self.name}' quota exceeded (HTTP {resp.status_code})",
                retry_after_seconds=retry_secs,
                bucket=self.quota_bucket,
            )
        if resp.status_code >= 400:
            raise ProviderError(f"Gemini provider '{self.name}' HTTP {resp.status_code}: {resp.text[:300]}")

        try:
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"Gemini provider '{self.name}' malformed response: {exc}") from exc

        if not text.strip():
            raise ProviderError(f"Gemini provider '{self.name}' returned empty text")

        return ProviderResponse(text=text, provider_name=self.name, latency_ms=latency_ms)

    async def _generate_via_cli(self, request: ProviderRequest) -> ProviderResponse:
        cmd = list(self.spec.command) if self.spec.command else ["vertex-gemini", "text"]
        if len(cmd) == 1 and Path(cmd[0]).name == "vertex-gemini":
            cmd.append("text")

        extra = self.spec.extra_body or {}
        if self.spec.model and not _has_any_flag(cmd, ("-m", "--model")):
            cmd.extend(["--model", self.spec.model])

        thinking = str(extra.get("thinking") or "").strip().lower()
        if thinking and not _has_any_flag(cmd, ("--thinking",)):
            cmd.extend(["--thinking", thinking])

        if self.spec.max_tokens > 0 and not _has_any_flag(cmd, ("--max-tokens",)):
            cmd.extend(["--max-tokens", str(self.spec.max_tokens)])

        if not _has_any_flag(cmd, ("--timeout",)):
            inner_timeout = max(1, int(self.spec.timeout_seconds))
            cmd.extend(["--timeout", str(inner_timeout)])

        pass_system_flag = bool(extra.get("pass_system_flag", True))
        system_flag = str(extra.get("system_flag") or "-s")
        image_flag = str(extra.get("image_flag") or "-i")

        static_prefix = request.prompt.static_prefix or ""
        static_bytes = len(static_prefix.encode("utf-8"))
        use_system_arg = (
            pass_system_flag
            and bool(static_prefix)
            and static_bytes <= _MAX_CLI_SYSTEM_ARG_BYTES
            and not _has_any_flag(cmd, ("-s", "--system", system_flag))
        )

        if use_system_arg:
            cmd.extend([system_flag, static_prefix])
            stdin_payload = request.prompt.dynamic_suffix
        else:
            stdin_payload = request.prompt.full_text

        img_temp_dir: tempfile.TemporaryDirectory[str] | None = None
        if self.spec.supports_vision and request.images:
            valid_imgs = [img for img in request.images if img.data is not None]
            if valid_imgs:
                img_temp_dir = tempfile.TemporaryDirectory(prefix="somebody_gemini_img_")
                tmp_root = Path(img_temp_dir.name)
                for idx, img in enumerate(valid_imgs, start=1):
                    assert img.data is not None
                    img_path = tmp_root / f"image_{idx}{_ext_for_mime(img.mime_type)}"
                    img_path.write_bytes(img.data)
                    cmd.extend([image_flag, str(img_path)])

        t0 = time.perf_counter()
        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError as exc:
                raise ProviderError(f"Gemini CLI command not found: {cmd[0]}") from exc

            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(stdin_payload.encode("utf-8")),
                    timeout=self.spec.timeout_seconds,
                )
            except TimeoutError as exc:
                proc.kill()
                await proc.wait()
                raise ProviderError(f"Gemini CLI '{self.name}' timed out") from exc
        finally:
            if img_temp_dir is not None:
                img_temp_dir.cleanup()

        latency_ms = (time.perf_counter() - t0) * 1000.0
        out_text = stdout.decode("utf-8", errors="replace").strip()
        err_text = stderr.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            combined = f"{err_text}\n{out_text}"
            if is_quota_error_text(combined):
                retry_secs = parse_retry_after_seconds(
                    combined, max_cooldown_seconds=self.spec.max_cooldown_seconds
                )
                raise QuotaExceededError(
                    f"Gemini CLI '{self.name}' quota exceeded",
                    retry_after_seconds=retry_secs,
                    bucket=self.quota_bucket,
                )
            raise ProviderError(f"Gemini CLI '{self.name}' exited with {proc.returncode}: {err_text[:300]}")

        if not out_text:
            raise ProviderError(f"Gemini CLI '{self.name}' returned empty stdout")

        return ProviderResponse(text=out_text, provider_name=self.name, latency_ms=latency_ms)
