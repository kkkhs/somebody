"""Provider base interfaces and structured error types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from somebody.models import ImageAttachment, ProviderSpec
from somebody.prompt.builder import BuiltPrompt


class ProviderError(RuntimeError):
    """Recoverable provider execution error that triggers fallback to the next tier."""


class QuotaExceededError(ProviderError):
    """Raised when a provider reports rate-limit or quota exhaustion."""

    def __init__(
        self,
        message: str,
        retry_after_seconds: float | None = None,
        bucket: str = "default",
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
        self.bucket = bucket


class ToolCallViolationError(ProviderError):
    """Raised when a CLI agent attempts a tool call or permission request."""


@dataclass(slots=True)
class ProviderRequest:
    prompt: BuiltPrompt
    images: list[ImageAttachment] = field(default_factory=list)
    context_preview: str = ""


@dataclass(slots=True)
class ProviderResponse:
    text: str
    provider_name: str
    latency_ms: float = 0.0


class BaseProvider(ABC):
    """Abstract interface for a single tier in the provider fallback chain."""

    def __init__(self, spec: ProviderSpec) -> None:
        self.spec = spec

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def quota_bucket(self) -> str:
        return self.spec.quota_bucket or self.spec.name

    @abstractmethod
    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        """Execute a pick-only selection request and return raw candidate text."""
