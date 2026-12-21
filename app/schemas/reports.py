"""контракт подачи жалоб"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.pagination import MAX_PUBLIC_ID


class ReportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["thread", "post", "banner"]
    target_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    board_slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    banner_version: UUID | None = None
    reason: Literal["spam", "threats", "personal_data", "board_rules", "other"]
    comment: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_target(self) -> ReportCreate:
        if self.target_type == "banner":
            if self.target_id is not None or self.board_slug is None or self.banner_version is None:
                raise ValueError("invalid banner target")
        elif (
            self.target_id is None or self.board_slug is not None or self.banner_version is not None
        ):
            raise ValueError("invalid publication target")
        return self


class ReportCursor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = 1
    created_at: datetime
    id: int = Field(gt=0, le=MAX_PUBLIC_ID)
    status: Literal["open", "dismissed", "closed"]
    board_id: int | None = Field(default=None, gt=0, le=MAX_PUBLIC_ID)
    target_type: Literal["thread", "post", "banner"] | None = None
    reason: Literal["spam", "threats", "personal_data", "board_rules", "other"] | None = None

    @field_validator("created_at")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone required")
        return value


class ReportTargetState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exists: bool
    hidden: bool | None
    thread_hidden: bool | None
    locked: bool | None
    board_active: bool | None
    banner_version: UUID | None = None


class ReportDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["dismiss", "close", "hide", "restore", "delete", "lock"]
    reason: str = Field(min_length=1, max_length=500)
    expected: ReportTargetState

    @field_validator("reason")
    @classmethod
    def reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason required")
        return value
