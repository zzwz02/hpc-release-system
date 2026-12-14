"""Request schemas and pure validation helpers for Jenkins failure endpoints."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FailureLifecycleRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reason: str = Field(default="", max_length=4000)


class FailureBatchLifecycleRequest(FailureLifecycleRequest):
    record_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(
        min_length=1,
        max_length=100,
    )
    action: Literal["trash", "restore", "purge"]

    @field_validator("record_ids")
    @classmethod
    def unique_ids(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("记录 ID 不能重复")
        return value


class FailureResponsibilityFeedbackCreate(BaseModel):
    feedback_type: str = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=4000)
    suggested_owner_account: str | None = Field(default=None, max_length=255)
    suggested_owner_role: str | None = Field(default=None, max_length=100)
    evidence: str | None = Field(default=None, max_length=4000)


class FailureResponsibilityResolutionCreate(BaseModel):
    source_repro_task_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    action: Literal["confirm", "correct", "unresolved"]
    final_owner_account: str | None = Field(default=None, max_length=255)
    final_owner_role: str | None = Field(default=None, max_length=100)
    final_reason_summary: str | None = Field(default=None, max_length=4000)
    final_action_suggestion: str | None = Field(default=None, max_length=4000)
    note: str | None = Field(default=None, max_length=4000)


class FailureReproCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=4000)


class TestCaseAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ecc_state: Literal["ON", "OFF"]
    chip: str = Field(min_length=1, max_length=100)
    arch: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=255)
    image_alias: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=512)
    image: str = Field(max_length=2048)
    reanalyze: bool = False


class FailureReproContinue(BaseModel):
    reason: str = Field(default="继续上次诊断", max_length=4000)
    agent_mode: Literal["original", "current_default"] = "original"
    expected_selection_revision: int | None = Field(default=None, ge=1)
