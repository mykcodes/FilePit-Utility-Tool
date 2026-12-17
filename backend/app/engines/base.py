"""Base engine contracts, operation descriptors, and execution data structures."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.constants import AvailabilityStatus, FileCategory, PremiumTier
from app.core.exceptions import InvalidParametersError


@dataclass(frozen=True, slots=True)
class ParameterDefinition:
    """Typed parameter metadata exposed dynamically via capability APIs."""

    name: str
    type: str
    description: str
    required: bool = False
    default: Any = None
    options: tuple[Any, ...] | None = None


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """Declarative specification for a single registered utility operation."""

    operation: str
    label: str
    description: str
    engine: str
    category: FileCategory
    input_formats: tuple[str, ...]
    output_format: str
    required_dependencies: tuple[str, ...] = ()
    resource_tier: str = "standard"
    premium_tier: PremiumTier = PremiumTier.FREE
    supports_multiple_inputs: bool = False
    min_inputs: int = 1
    max_inputs: int = 1
    conditional_dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    parameters: tuple[ParameterDefinition, ...] = ()
    caveats: str | None = None
    implemented: bool = True


@dataclass(frozen=True, slots=True)
class DependencyStatusInfo:
    """Live availability status for an engine dependency."""

    name: str
    available: bool
    required_for: list[str]
    details: str | None = None
    executable_found: bool = False


@dataclass(slots=True)
class EngineExecutionInput:
    """Isolated runtime context passed to a processing engine."""

    job_id: str
    operation: str
    primary_input_path: Path
    primary_original_name: str
    primary_format: str
    workdir: Path
    parameters: dict[str, Any] = field(default_factory=dict)
    additional_inputs: list[tuple[Path, str, str]] = field(default_factory=list)
    progress_callback: Callable[[int, str], None] = lambda _pct, _msg: None
    cancel_check: Callable[[], bool] = lambda: False


@dataclass(slots=True)
class EngineExecutionOutput:
    """Validated result produced by a processing engine."""

    output_path: Path
    output_format: str
    output_mime: str
    output_filename: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResolvedOperation:
    """OperationSpec enriched with live dependency availability."""

    spec: OperationSpec
    availability_status: AvailabilityStatus
    available: bool
    missing_dependencies: tuple[str, ...]


class BaseProcessingEngine(ABC):
    """Interface all processing engines (document, image, media, AI) implement."""

    name: str
    category: FileCategory

    @staticmethod
    def _parse_int(value: Any, name: str) -> int:
        if isinstance(value, bool):
            raise InvalidParametersError(f"Parameter '{name}' must be an integer.")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise InvalidParametersError(f"Parameter '{name}' must be an integer.") from exc

    @staticmethod
    def _parse_float(value: Any, name: str) -> float:
        if isinstance(value, bool):
            raise InvalidParametersError(f"Parameter '{name}' must be a number.")
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise InvalidParametersError(f"Parameter '{name}' must be a number.") from exc
        if num != num or abs(num) == float("inf"):
            raise InvalidParametersError(f"Parameter '{name}' must be a finite number.")
        return num

    @staticmethod
    def _parse_bool(value: Any, default: bool) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in {"1", "true", "yes"}:
                return True
            if norm in {"0", "false", "no"}:
                return False
        raise InvalidParametersError("Boolean parameter must be true or false.")

    @abstractmethod
    def list_operations(self) -> list[OperationSpec]:
        """Return all operations declared by this engine."""

    @abstractmethod
    def check_dependencies(self) -> dict[str, DependencyStatusInfo]:
        """Inspect runtime availability of all dependencies required by this engine."""

    @abstractmethod
    def validate_parameters(
        self,
        operation: str,
        parameters: dict[str, Any],
        input_metadata: dict[str, Any] | None = None,
        additional_input_count: int = 0,
    ) -> dict[str, Any]:
        """Validate and normalize operation parameters prior to queuing."""

    @abstractmethod
    def execute(self, task: EngineExecutionInput) -> EngineExecutionOutput:
        """Execute operation inside task.workdir and return validated output metadata."""
