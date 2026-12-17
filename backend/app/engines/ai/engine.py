"""AI Processing Engine architectural integration point (planned operations)."""

from __future__ import annotations

from typing import Any

from app.core.constants import FileCategory, PremiumTier
from app.core.exceptions import UnsupportedConversionError
from app.engines.ai.base import BaseAIProvider, GoogleGeminiProvider, GrokProvider, MistralProvider
from app.engines.base import (
    BaseProcessingEngine,
    DependencyStatusInfo,
    EngineExecutionInput,
    EngineExecutionOutput,
    OperationSpec,
)


class AIProcessingEngine(BaseProcessingEngine):
    """Architectural integration point for future AI-powered document & media utilities."""

    name = "ai"
    category = FileCategory.DOCUMENT

    def __init__(self) -> None:
        self._providers: dict[str, BaseAIProvider] = {
            "google_gemini": GoogleGeminiProvider(),
            "mistral": MistralProvider(),
            "grok": GrokProvider(),
        }
        self._specs: list[OperationSpec] = [
            OperationSpec(
                operation="ai_summarize_document",
                label="Summarize Document (AI)",
                description="Planned: Generate structured summaries from PDF/DOCX content with explicit consent.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf", "docx", "txt"),
                output_format="txt",
                required_dependencies=("ai_provider",),
                resource_tier="heavy",
                premium_tier=PremiumTier.PRO,
                caveats="Requires explicit user consent and configured external/self-hosted AI provider.",
                implemented=False,
            ),
            OperationSpec(
                operation="ai_ocr_enhance",
                label="OCR & Searchable Document Enhancement",
                description="Planned: Extract and enhance text from scanned PDFs and document images.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf", "png", "jpg"),
                output_format="pdf",
                required_dependencies=("ai_provider",),
                resource_tier="heavy",
                premium_tier=PremiumTier.PRO,
                implemented=False,
            ),
            OperationSpec(
                operation="ai_natural_language_command",
                label="Natural-Language File Operation",
                description="Planned: Translate user intent into safe validated engine pipelines.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf", "docx", "xlsx", "csv"),
                output_format="txt",
                required_dependencies=("ai_provider",),
                resource_tier="heavy",
                premium_tier=PremiumTier.PRO,
                implemented=False,
            ),
        ]

    def list_operations(self) -> list[OperationSpec]:
        return list(self._specs)

    def check_dependencies(self) -> dict[str, DependencyStatusInfo]:
        configured = [name for name, p in self._providers.items() if p.is_configured()]
        return {
            "ai_provider": DependencyStatusInfo(
                name="ai_provider",
                available=bool(configured),
                required_for=[spec.operation for spec in self._specs],
                details=(
                    f"Configured providers: {', '.join(configured)}"
                    if configured
                    else "No external AI provider is enabled in the local zero-dependency prototype."
                ),
            )
        }

    def validate_parameters(
        self,
        operation: str,
        parameters: dict[str, Any],
        input_metadata: dict[str, Any] | None = None,
        additional_input_count: int = 0,
    ) -> dict[str, Any]:
        raise UnsupportedConversionError(
            f"AI operation '{operation}' is planned for a future release and is not enabled in this prototype."
        )

    def execute(self, task: EngineExecutionInput) -> EngineExecutionOutput:
        raise UnsupportedConversionError(
            f"AI operation '{task.operation}' is planned for a future release and is not enabled in this prototype."
        )
