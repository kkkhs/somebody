"""Pluggable provider chain and quota circuit breaker."""

from somebody.providers.anthropic import AnthropicProvider
from somebody.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    QuotaExceededError,
    ToolCallViolationError,
)
from somebody.providers.chain import ProviderChain, create_provider
from somebody.providers.cli_agent import CLI_USER_PREFIX, CLIAgentProvider, build_cli_payload, detect_tool_violation
from somebody.providers.gemini import GeminiProvider
from somebody.providers.mock import MockLLMProvider
from somebody.providers.openai_compat import OpenAICompatProvider
from somebody.providers.quota import QuotaCircuitBreaker, is_quota_error_text, parse_retry_after_seconds

__all__ = [
    "AnthropicProvider",
    "BaseProvider",
    "CLI_USER_PREFIX",
    "CLIAgentProvider",
    "GeminiProvider",
    "MockLLMProvider",
    "OpenAICompatProvider",
    "ProviderChain",
    "ProviderError",
    "ProviderRequest",
    "ProviderResponse",
    "QuotaCircuitBreaker",
    "QuotaExceededError",
    "ToolCallViolationError",
    "build_cli_payload",
    "create_provider",
    "detect_tool_violation",
    "is_quota_error_text",
    "parse_retry_after_seconds",
]
