from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class RemixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[0-9a-f]{64}$")
    trial: bool = False
    starts: list[StrictInt] = Field(min_length=1, max_length=2000)


class Replacement(BaseModel):
    whole: Literal["kol", "one_take", "interview", "promo"] | None = None
    asset_id: int
    source_id: int
    version: int
    original_name: str
    name: str
    original: bool
    segment: int | None
    first_shot: int
    last_shot: int
    start_frame: int
    end_frame: int
    duration_ms: float
    speed: float
    speech: str
    edits: dict[int, "Replacement"] = Field(default_factory=dict)


class Position(BaseModel):
    first_shot: int
    last_shot: int
    start_frame: int
    end_frame: int
    start_ms: float
    end_ms: float
    name: str
    speech: str
    requires: list[str]
    reason: str
    replacement: Replacement | None = None


class RemixPlan(BaseModel):
    source_id: int
    original_name: str
    version: int
    has_audio: bool
    trial: bool
    positions: list[Position]
    replaced: int
    status: Literal["ready", "partial", "unchanged"]
    token: str

    @property
    def duration_ms(self):
        return sum(output_duration(r) for r in self.positions)


def output_duration(row):
    v = row.replacement
    return v.duration_ms if v and v.whole else row.end_ms - row.start_ms


class RemixJob(BaseModel):
    id: int
    status: Literal["queued", "processing", "ready", "failed", "cancelled"]
    progress: int
    error: str | None
    plan: RemixPlan
    exported: bool
    frame_count: int | None = None
