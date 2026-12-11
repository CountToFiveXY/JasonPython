"""Request and response models for remote Asphalt tasks."""

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, model_validator


class AsphaltTaskType(str, Enum):
    RESET = "RESET"
    REFILL_ADS = "REFILL_ADS"
    PACKS = "PACKS"
    START_GAME = "START_GAME"
    CLOSE_GAME = "CLOSE_GAME"
    WINDOW = "WINDOW"
    EVENT = "EVENT"
    ROUTE = "ROUTE"
    STOP = "STOP"
    GAME_MODE = "GAME_MODE"
    SEQUENCE = "SEQUENCE"

    @property
    def supports_repeat(self) -> bool:
        return self in (AsphaltTaskType.REFILL_ADS, AsphaltTaskType.EVENT)


class AsphaltTaskRequest(BaseModel):
    type: AsphaltTaskType
    repeat: int | None = Field(default=None, ge=1, le=99)

    track_completion: bool = Field(default=False, exclude=True)

    @model_validator(mode="after")
    def validate_repeat(self) -> "AsphaltTaskRequest":
        if self.type == AsphaltTaskType.SEQUENCE:
            raise ValueError("Use POST /v1/asphalt-tasks/sequences for sequences")
        if self.track_completion and self.type not in (AsphaltTaskType.RESET, AsphaltTaskType.CLOSE_GAME):
            raise ValueError("track_completion is only supported for RESET and CLOSE_GAME")
        if not self.type.supports_repeat and self.repeat is not None:
            raise ValueError("repeat is only supported for REFILL_ADS and EVENT")
        if self.type.supports_repeat and self.repeat is None:
            self.repeat = 8
        return self


class AsphaltTaskResponse(AsphaltTaskRequest):
    topic: str
    message_id: str
    task_id: UUID | None = None


SequenceAction = Literal["EVENT", "REFILL_ADS", "RESET", "START_GAME", "CLOSE_GAME",
                         "PACKS", "WINDOW", "ROUTE", "GAME_MODE"]
WaitSeconds = Annotated[int, Field(strict=True, ge=1, le=86_400)]


class AsphaltSequenceRequest(BaseModel):
    job_id: UUID
    expression: str = Field(min_length=1, max_length=200)
    steps: list[SequenceAction | WaitSeconds] = Field(min_length=1, max_length=1_000)

    @model_validator(mode="after")
    def validate_waits(self) -> "AsphaltSequenceRequest":
        if sum(step for step in self.steps if isinstance(step, int)) > 86_400:
            raise ValueError("Total wait time cannot exceed 24 hours")
        return self


class AsphaltSequenceResponse(BaseModel):
    task_id: UUID


class RefillStatus(str, Enum):
    QUEUED = "QUEUED"
    SUBMITTED = "SUBMITTED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class RefillResult(BaseModel):
    task_id: UUID
    status: RefillStatus
    error: str | None = Field(default=None, max_length=500)
    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}-r[1-9][0-9]?$")
    start_time: AwareDatetime | None = None
    finish_time: AwareDatetime | None = None
    sequence_revision: int | None = Field(default=None, ge=1)
    completed_steps: int | None = Field(default=None, ge=0)
    current_step: str | None = Field(default=None, max_length=100)


class AsphaltTaskSnapshot(RefillResult):
    type: AsphaltTaskType
    repeat: int | None = None
    completed_runs: int | None = None
    expression: str | None = None
    total_steps: int | None = None


class AsphaltTaskHistoryEntry(AsphaltTaskSnapshot):
    requested_at: datetime


class AsphaltRunTiming(BaseModel):
    run_id: str
    number: int
    start_time: AwareDatetime | None = None
    finish_time: AwareDatetime | None = None
