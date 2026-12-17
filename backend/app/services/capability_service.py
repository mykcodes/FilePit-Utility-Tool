"""Dynamic capability resolution service backed by the centralized EngineRegistry."""

from __future__ import annotations

from app.database.models.file import StoredFile
from app.engines.base import ResolvedOperation
from app.engines.registry import EngineRegistry
from app.schemas.capability import (
    AllCapabilitiesData,
    CapabilityItem,
    FileCapabilitiesData,
    ParameterSpec,
)


class CapabilityService:
    """Translates registered engine specs into API-ready capability descriptors."""

    def __init__(self, registry: EngineRegistry) -> None:
        self._registry = registry

    @staticmethod
    def to_schema(resolved: ResolvedOperation, detected_format: str | None = None) -> CapabilityItem:
        spec = resolved.spec
        resolved_out = (
            detected_format
            if detected_format and spec.output_format == "same_as_input"
            else spec.output_format
        )
        return CapabilityItem(
            operation=spec.operation,
            label=spec.label,
            description=spec.description,
            engine=spec.engine,
            category=spec.category.value,
            input_formats=list(spec.input_formats),
            output_format=resolved_out,
            availability_status=resolved.availability_status.value,
            available=resolved.available,
            required_dependencies=list(spec.required_dependencies),
            missing_dependencies=list(resolved.missing_dependencies),
            conditional_dependencies={k: list(v) for k, v in spec.conditional_dependencies.items()},
            resource_tier=spec.resource_tier,
            premium_tier=spec.premium_tier.value,
            supports_multiple_inputs=spec.supports_multiple_inputs,
            min_inputs=spec.min_inputs,
            max_inputs=spec.max_inputs,
            parameters=[
                ParameterSpec(
                    name=p.name,
                    type=p.type,
                    required=p.required,
                    default=p.default,
                    description=p.description,
                    options=list(p.options) if p.options is not None else None,
                )
                for p in spec.parameters
            ],
            caveats=spec.caveats,
        )

    def list_all_capabilities(self) -> AllCapabilitiesData:
        resolved = self._registry.list_all_capabilities()
        items = [self.to_schema(item) for item in resolved]
        available_count = sum(1 for item in items if item.available)
        return AllCapabilitiesData(
            capabilities=items,
            total_count=len(items),
            available_count=available_count,
        )

    def get_capabilities_for_file(self, file_record: StoredFile) -> FileCapabilitiesData:
        available_resolved, unavailable_resolved = self._registry.resolve_for_format(
            file_record.detected_format
        )
        available_items = [self.to_schema(item, file_record.detected_format) for item in available_resolved]
        unavailable_items = [self.to_schema(item, file_record.detected_format) for item in unavailable_resolved]

        # If the file itself failed support checks, no operations can run
        if not file_record.is_supported:
            unavailable_items = available_items + unavailable_items
            available_items = []
        elif file_record.detected_format == "pdf" and (file_record.metadata_json or {}).get("encrypted"):
            # Encrypted PDFs can only execute pdf_decrypt until decrypted
            decrypt_only = [op for op in available_items if op.operation == "pdf_decrypt"]
            locked_ops = [op for op in available_items if op.operation != "pdf_decrypt"]
            unavailable_items = locked_ops + unavailable_items
            available_items = decrypt_only
        elif file_record.detected_format == "pdf":
            # Unencrypted PDFs should not offer pdf_decrypt as an active operation
            non_decrypt = [op for op in available_items if op.operation != "pdf_decrypt"]
            decrypt_ops = [op for op in available_items if op.operation == "pdf_decrypt"]
            unavailable_items = decrypt_ops + unavailable_items
            available_items = non_decrypt
        elif file_record.category == "video" and (file_record.metadata_json or {}).get("has_audio") is False:
            # Videos without audio streams cannot extract MP3 audio
            with_audio = [op for op in available_items if op.operation != "video_to_mp3"]
            audio_only = [op for op in available_items if op.operation == "video_to_mp3"]
            unavailable_items = audio_only + unavailable_items
            available_items = with_audio

        return FileCapabilitiesData(
            file_id=file_record.id,
            detected_type=file_record.detected_mime,
            detected_format=file_record.detected_format,
            category=file_record.category,
            is_supported=file_record.is_supported,
            support_note=file_record.support_note,
            available_operations=available_items,
            unavailable_operations=unavailable_items,
        )
