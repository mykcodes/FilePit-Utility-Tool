"""Pydantic schemas for capability discovery endpoints."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ParameterSpec(BaseModel):
    name: str
    type: str
    required: bool = False
    default: Any = None
    description: str
    options: list[Any] | None = None


class CapabilityItem(BaseModel):
    operation: str
    label: str
    description: str
    engine: str
    category: str
    input_formats: list[str]
    output_format: str
    availability_status: str
    available: bool
    required_dependencies: list[str] = Field(default_factory=list)
    missing_dependencies: list[str] = Field(default_factory=list)
    conditional_dependencies: dict[str, list[str]] = Field(default_factory=dict)
    resource_tier: str = "standard"
    premium_tier: str = "free"
    supports_multiple_inputs: bool = False
    min_inputs: int = 1
    max_inputs: int = 1
    parameters: list[ParameterSpec] = Field(default_factory=list)
    caveats: str | None = None


class FileCapabilitiesData(BaseModel):
    file_id: str
    detected_type: str
    detected_format: str
    category: str
    is_supported: bool
    support_note: str | None = None
    available_operations: list[CapabilityItem]
    unavailable_operations: list[CapabilityItem] = Field(default_factory=list)


class AllCapabilitiesData(BaseModel):
    capabilities: list[CapabilityItem]
    total_count: int
    available_count: int
