"""Sandboxed CLI Agent subprocess provider with tempdir isolation, slash guard, and tool-call kill switch."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import tempfile
import time
from pathlib import Path

from somebody.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    QuotaExceededError,
    ToolCallViolationError,
)
from somebody.providers.quota import is_quota_error_text, parse_retry_after_seconds

# Fixed prefix prepended to CLI user input so messages beginning with '/' are never parsed as slash commands.
CLI_USER_PREFIX = "以下是需要你接话的群聊消息："

CLI_NO_TOOL_GUARD = (
    "【安全硬约束】严禁调用任何工具、终端命令、文件读写、网络请求或申请任何权限。"
    "你只允许直接以纯文本输出 回复1：、回复2：、回复3：。"
)

# Streaming detection patterns for unauthorized tool calls or permission prompts
_TOOL_VIOLATION_RE = re.compile(
    r"(?:<tool_use\b|<function_call\b|\"type\"\s*:\s*\"tool_use\"|\"tool_calls\"\s*:|"
    r"\b(?:Bash|Read|Write|Edit|Shell|RunCommand|WebFetch)\s*\(|"
    r"permission\s+required|allow\s+tool|approve\s+tool|requesting\s+permission|"
    r"请求权限|申请执行权限|是否允许调用工具|调用工具[:：])",
    re.IGNORECASE,
)


def build_cli_payload(request: ProviderRequest) -> str:
    """Assemble safe CLI stdin payload with leading slash-command guard and no-tool directive."""
    return (
        f"{CLI_USER_PREFIX}\n"
        f"{CLI_NO_TOOL_GUARD}\n\n"
        f"{request.prompt.static_prefix}\n\n"
        f"{request.prompt.dynamic_suffix}\n"
    )


def detect_tool_violation(line: str) -> bool:
    """Return True if a streamed output line indicates an attempted tool invocation or permission prompt."""
    return bool(_TOOL_VIOLATION_RE.search(line or ""))


class CLIAgentProvider(BaseProvider):
    """Wraps a CLI agent subprocess inside a fresh empty tempdir with strict streaming tool guard."""

    def __init__(self, spec) -> None:
        super().__init__(spec)
        self.last_temp_dir: Path | None = None

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        if not self.spec.command:
            raise ProviderError(f"CLI agent provider '{self.name}' missing command")

        tmp_dir = Path(tempfile.mkdtemp(prefix="somebody-cli-"))
        self.last_temp_dir = tmp_dir
        payload = build_cli_payload(request)
        t0 = time.perf_counter()
        proc: asyncio.subprocess.Process | None = None

        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.spec.command,
                    cwd=str(tmp_dir),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError as exc:
                raise ProviderError(f"CLI executable not found: {self.spec.command[0]}") from exc

            assert proc.stdin is not None
            assert proc.stdout is not None
            assert proc.stderr is not None

            proc.stdin.write(payload.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            stdout_lines: list[str] = []
            stderr_lines: list[str] = []
            violation_event = asyncio.Event()
            violation_detail: list[str] = []

            async def _read_stream(stream: asyncio.StreamReader, sink: list[str]) -> None:
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace")
                    if detect_tool_violation(line):
                        violation_detail.append(line.strip()[:160])
                        violation_event.set()
                        with contextlib.suppress(ProcessLookupError):
                            proc.kill()
                        return
                    sink.append(line)

            async def _run_readers() -> None:
                await asyncio.gather(
                    _read_stream(proc.stdout, stdout_lines),  # type: ignore[arg-type]
                    _read_stream(proc.stderr, stderr_lines),  # type: ignore[arg-type]
                )
                await proc.wait()

            try:
                await asyncio.wait_for(_run_readers(), timeout=self.spec.timeout_seconds)
            except TimeoutError as exc:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
                raise ProviderError(
                    f"CLI agent '{self.name}' timed out after {self.spec.timeout_seconds}s"
                ) from exc

            if violation_event.is_set():
                detail = violation_detail[0] if violation_detail else "tool call detected"
                raise ToolCallViolationError(
                    f"CLI agent '{self.name}' aborted due to tool/permission attempt: {detail}"
                )

            out_text = "".join(stdout_lines).strip()
            err_text = "".join(stderr_lines).strip()
            combined = f"{err_text}\n{out_text}"
            latency_ms = (time.perf_counter() - t0) * 1000.0

            if proc.returncode != 0:
                if is_quota_error_text(combined):
                    retry_secs = parse_retry_after_seconds(
                        combined, max_cooldown_seconds=self.spec.max_cooldown_seconds
                    )
                    raise QuotaExceededError(
                        f"CLI agent '{self.name}' quota exceeded: {combined[:200]}",
                        retry_after_seconds=retry_secs,
                        bucket=self.quota_bucket,
                    )
                raise ProviderError(
                    f"CLI agent '{self.name}' exited with code {proc.returncode}: {err_text[:240]}"
                )

            if is_quota_error_text(out_text) and "回复1" not in out_text:
                retry_secs = parse_retry_after_seconds(
                    out_text, max_cooldown_seconds=self.spec.max_cooldown_seconds
                )
                raise QuotaExceededError(
                    f"CLI agent '{self.name}' reported quota limit in output",
                    retry_after_seconds=retry_secs,
                    bucket=self.quota_bucket,
                )

            if not out_text:
                raise ProviderError(f"CLI agent '{self.name}' returned empty output")

            return ProviderResponse(text=out_text, provider_name=self.name, latency_ms=latency_ms)
        finally:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
            shutil.rmtree(tmp_dir, ignore_errors=True)
