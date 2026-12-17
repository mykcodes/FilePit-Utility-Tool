"""Provider-independent AI abstraction layer with strict user-consent requirements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.exceptions import UnsupportedConversionError


@dataclass(frozen=True, slots=True)
class AIProviderRequest:
    """Normalized request payload across external AI providers."""

    task_type: str
    prompt: str
    file_path: Path | None = None
    explicit_user_consent: bool = False
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AIProviderResponse:
    """Normalized response returned by an AI provider adapter."""

    provider_name: str
    model_name: str
    output_text: str
    usage: dict[str, Any] = field(default_factory=dict)


class BaseAIProvider(ABC):
    """Common provider interface for Google Gemini, Mistral, Grok, and local/self-hosted models."""

    provider_name: str

    def ensure_user_consent(self, request: AIProviderRequest) -> None:
        if not request.explicit_user_consent:
            raise PermissionError(
                "External AI transmission requires explicit user consent before sending user files."
            )

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required API credentials/endpoints are explicitly configured."""

    @abstractmethod
    def execute_task(self, request: AIProviderRequest) -> AIProviderResponse:
        """Execute an AI task against this provider without silent fallback to other providers."""


class UnconfiguredProviderStub(BaseAIProvider):
    """Base stub documenting provider integration boundaries without transmitting data."""

    def __init__(self, provider_name: str) -> None:
        self.provider_name = provider_name

    def is_configured(self) -> bool:
        return False

    def execute_task(self, request: AIProviderRequest) -> AIProviderResponse:
        self.ensure_user_consent(request)
        raise UnsupportedConversionError(
            f"AI provider '{self.provider_name}' is architecturally stubbed and disabled in this prototype."
        )


class GoogleGeminiProvider(UnconfiguredProviderStub):
    def __init__(self) -> None:
        super().__init__("google_gemini")


class MistralProvider(UnconfiguredProviderStub):
    def __init__(self) -> None:
        super().__init__("mistral")


class GrokProvider(UnconfiguredProviderStub):
    def __init__(self) -> None:
        super().__init__("grok")
