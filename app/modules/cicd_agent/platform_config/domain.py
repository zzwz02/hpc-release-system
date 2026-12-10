"""Request schemas for CICD Agent failure-notification endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FailureNotificationPreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)


class DingTalkBindingAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["enable", "disable", "unbind"]


class DingTalkBindingCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
