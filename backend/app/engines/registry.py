"""Centralized capability and processing engine registry."""

from __future__ import annotations

from app.core.constants import AvailabilityStatus, ErrorCode
from app.core.exceptions import NotFoundAppError, UnsupportedConversionError
from app.engines.base import (
    BaseProcessingEngine,
    DependencyStatusInfo,
    OperationSpec,
    ResolvedOperation,
)


class EngineRegistry:
    """Central registry mapping operations and file formats to independent processing engines."""

    def __init__(self) -> None:
        self._engines: dict[str, BaseProcessingEngine] = {}
        self._operations: dict[str, tuple[OperationSpec, BaseProcessingEngine]] = {}

    def register_engine(self, engine: BaseProcessingEngine) -> None:
        """Register an engine and all of its declared operations."""
        if engine.name in self._engines:
            raise ValueError(f"Engine '{engine.name}' is already registered.")
        self._engines[engine.name] = engine
        for spec in engine.list_operations():
            if spec.operation in self._operations:
                raise ValueError(f"Duplicate operation identifier '{spec.operation}'.")
            self._operations[spec.operation] = (spec, engine)

    def get_engine(self, engine_name: str) -> BaseProcessingEngine:
        engine = self._engines.get(engine_name)
        if engine is None:
            raise NotFoundAppError(ErrorCode.NOT_FOUND, f"Processing engine '{engine_name}' not found.")
        return engine

    def get_operation_entry(self, operation: str) -> tuple[OperationSpec, BaseProcessingEngine]:
        entry = self._operations.get(operation)
        if entry is None:
            raise UnsupportedConversionError(
                f"Operation '{operation}' is not registered.",
                details={"operation": operation},
            )
        return entry

    def get_dependency_statuses(self) -> dict[str, DependencyStatusInfo]:
        """Collect dependency availability across all registered engines."""
        merged: dict[str, DependencyStatusInfo] = {}
        for engine in self._engines.values():
            for dep_name, dep_info in engine.check_dependencies().items():
                if dep_name in merged:
                    existing = merged[dep_name]
                    combined_required = sorted(set(existing.required_for + dep_info.required_for))
                    merged[dep_name] = DependencyStatusInfo(
                        name=dep_name,
                        available=existing.available and dep_info.available,
                        required_for=combined_required,
                        details=existing.details or dep_info.details,
                        executable_found=existing.executable_found or dep_info.executable_found,
                    )
                else:
                    merged[dep_name] = dep_info
        return merged

    def resolve_operation(
        self,
        spec: OperationSpec,
        deps: dict[str, DependencyStatusInfo] | None = None,
        *,
        input_format: str | None = None,
    ) -> ResolvedOperation:
        """Compute live availability for a single OperationSpec."""
        dep_map = deps if deps is not None else self.get_dependency_statuses()
        cond_deps = spec.conditional_dependencies.get(input_format.lower(), ()) if input_format else ()
        all_required = list(dict.fromkeys([*spec.required_dependencies, *cond_deps]))

        if not spec.implemented:
            return ResolvedOperation(
                spec=spec,
                availability_status=AvailabilityStatus.PLANNED,
                available=False,
                missing_dependencies=tuple(
                    d for d in all_required if d in dep_map and not dep_map[d].available
                ),
            )

        missing = tuple(
            dep for dep in all_required
            if dep not in dep_map or not dep_map[dep].available
        )
        if missing:
            return ResolvedOperation(
                spec=spec,
                availability_status=AvailabilityStatus.UNAVAILABLE,
                available=False,
                missing_dependencies=missing,
            )
        return ResolvedOperation(
            spec=spec,
            availability_status=AvailabilityStatus.AVAILABLE,
            available=True,
            missing_dependencies=(),
        )

    def list_all_capabilities(self) -> list[ResolvedOperation]:
        """Return every registered operation with live availability."""
        deps = self.get_dependency_statuses()
        return [
            self.resolve_operation(spec, deps)
            for spec, _ in self._operations.values()
        ]

    def resolve_for_format(self, file_format: str) -> tuple[list[ResolvedOperation], list[ResolvedOperation]]:
        """Return (available_operations, unavailable_or_planned_operations) matching file_format."""
        fmt = file_format.lower()
        deps = self.get_dependency_statuses()
        available: list[ResolvedOperation] = []
        unavailable: list[ResolvedOperation] = []

        for spec, _ in self._operations.values():
            if fmt in spec.input_formats:
                resolved = self.resolve_operation(spec, deps, input_format=fmt)
                if resolved.available:
                    available.append(resolved)
                else:
                    unavailable.append(resolved)
        return available, unavailable


def create_default_registry(settings) -> EngineRegistry:
    """Instantiate and populate the centralized EngineRegistry with all platform engines."""
    from app.engines.ai.engine import AIProcessingEngine
    from app.engines.documents.engine import DocumentProcessingEngine
    from app.engines.images.engine import ImageProcessingEngine
    from app.engines.media.engine import MediaProcessingEngine

    registry = EngineRegistry()
    registry.register_engine(DocumentProcessingEngine(settings))
    registry.register_engine(ImageProcessingEngine(settings))
    registry.register_engine(MediaProcessingEngine(settings))
    registry.register_engine(AIProcessingEngine())
    return registry
