from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, StrictInt, field_validator

ClipStatus = Literal["queued", "processing", "ready", "failed"]


class ClipUploadIn(BaseModel):
    destination: Literal["benchmark", "material"] = "benchmark"
    brand_id: int = Field(gt=0)
    spu_id: int = Field(gt=0)
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0, lt=2**63)
    batch_id: str = Field(min_length=1, max_length=64)

    @field_validator("filename")
    @classmethod
    def filename_only(cls, value: str) -> str:
        value = value.strip()
        if value in {"", ".", ".."} or any(c in value for c in "/\\:\x00\r\n"):
            raise ValueError("请使用有效文件名")
        return value


class ClipUploadOut(BaseModel):
    upload_id: int
    chunk_size: int
    received: list[int]


class ClipUploaded(BaseModel):
    source_id: int
    duplicate: bool


class ClipDelete(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=200)


class ClipSourceOut(BaseModel):
    id: int
    brand_id: int
    spu_id: int
    brand_name: str
    spu_name: str
    original_name: str
    size_bytes: int
    created_at: datetime
    created_by: int
    creator_name: str
    status: ClipStatus
    progress: int
    error: str | None
    duration_ms: int = 0
    frame_count: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    segment_count: int
    confirmed: bool


class ClipList(BaseModel):
    items: list[ClipSourceOut]
    total: int


class ClipBatch(BaseModel):
    id: str
    created_at: datetime
    count: int


class ClipCreator(BaseModel):
    id: int
    name: str


class ClipFilters(BaseModel):
    creators: list[ClipCreator]
    batches: list[ClipBatch]


class ClipDetail(ClipSourceOut):
    can_review: bool
    engine: str
    script_enabled: bool = False
    clean_enabled: bool = False
    frame_times_ms: list[float]
    cuts: list[int]
    original_cuts: list[int]
    confirmed_cuts: list[int] | None
    version: int


class ClipExportIn(BaseModel):
    version: StrictInt = Field(ge=0)


class ClipCutsIn(ClipExportIn):
    cuts: list[StrictInt]
    confirm: bool


class ClipExportOut(BaseModel):
    id: int
    status: ClipStatus
    progress: int
    error: str | None


class VolcKeyIn(BaseModel):
    key: SecretStr


class VolcKeyStatus(BaseModel):
    configured: bool
    verified_at: str | None = None
    seed_visible: bool | None = None


class ClipTrialTiming(BaseModel):
    inference: float = Field(gt=0, allow_inf_nan=False)
    total: float = Field(gt=0, allow_inf_nan=False)


class ClipCleanTrial(BaseModel):
    engine: Literal["propainter"]
    shot: int = Field(gt=0)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    fps: int = Field(gt=0)
    height: int = Field(gt=0)
    input_width: int = Field(gt=0)
    input_height: int = Field(gt=0)
    times: ClipTrialTiming
    device: str | None = None
    peak_mib: int | None = Field(default=None, ge=0)
    reference: "ClipCloudJob | None" = None


class ClipCloudIn(ClipExportIn):
    consent: Literal["upload-to-mediakit"]
    shot: StrictInt | None = Field(gt=0)


class ClipCloudTiming(BaseModel):
    duration_s: float | None = None
    cloud_s: int | None = None
    total_s: float | None = None


class ClipCloudJob(ClipExportOut):
    timing: ClipCloudTiming | None = None
    shot: int | None
    count: int
    resume: bool
    blocked: bool = False


class ClipShotRange(BaseModel):
    start_frame: int
    end_frame: int
    first_shot: int
    last_shot: int


class ClipActionSequence(ClipShotRange):
    parts: list[ClipShotRange]


class ClipPortraitUnit(ClipShotRange):
    brand_id: int
    spu_id: int
    source_id: int
    version: int
    name: str
    duration_ms: int
    subtype: Literal["状态展示", "妆前妆后"]
    family_key: str
    origin_key: str | None = None
    origin_candidates: list[str] = Field(default_factory=list)


class ClipPortraitOption(BaseModel):
    preferred: ClipPortraitUnit
    other_edits: list[ClipPortraitUnit] = Field(default_factory=list)


class ClipPortraitWithheld(BaseModel):
    unit: ClipPortraitUnit
    reason: Literal["similar", "already_used"]


class ClipPortraitChoices(BaseModel):
    target: ClipPortraitUnit
    alternatives: list[ClipPortraitOption] = Field(default_factory=list)
    visual_candidates: list[ClipPortraitOption] = Field(default_factory=list)
    same_origin: list[ClipPortraitUnit] = Field(default_factory=list)
    withheld: list[ClipPortraitWithheld] = Field(default_factory=list)


class ClipOriginal(ClipShotRange):
    kind: Literal["one_take", "kol", "interview", "promo"]


class ClipOriginalItem(ClipOriginal):
    source_id: int
    version: int
    original_name: str
    has_audio: bool
    duration_ms: int
    ready: bool
    replace_scope: Literal["whole"] = "whole"


class ClipReplacementIn(ClipExportIn):
    start_frame: StrictInt = Field(ge=0)
    end_frame: StrictInt = Field(gt=0)
    candidate_id: StrictInt = Field(gt=0)
    candidate_version: StrictInt = Field(gt=0)
    candidate_start: StrictInt = Field(ge=0)
    candidate_end: StrictInt = Field(gt=0)


class ClipOneTakeIn(ClipExportIn):
    start_frame: StrictInt = Field(ge=0)
    end_frame: StrictInt = Field(gt=0)
    enabled: bool


class ClipCleanOut(BaseModel):
    originals: list[ClipOriginal] = Field(default_factory=list)
    version: int
    configured: bool
    jobs: list[ClipCloudJob]
    trial: ClipCleanTrial | None = None


class ClipLine(BaseModel):
    start_ms: int
    end_ms: int
    text: str
    origin: Literal["audio", "matched", "confirmed", "screen"]
    is_speech: bool | None = None
    edit: str | None = None


class ClipScriptOut(BaseModel):
    job_id: int
    status: ClipStatus
    progress: int
    error: str | None = None
    revision: int = 0
    separated: bool = False
    ocr: bool = False
    lines: list[ClipLine] = Field(default_factory=list)


class ClipLineEdit(BaseModel):
    job_id: StrictInt = Field(gt=0)
    revision: StrictInt = Field(gt=0)
    index: StrictInt = Field(ge=0)
    text: str | None = Field(default=None, max_length=500)

    @field_validator("text")
    @classmethod
    def clean_text(cls, text: str | None) -> str | None:
        if text is not None and not text.strip():
            raise ValueError("台词不能为空")
        return text.strip() if text is not None else None


GroupCategory = Literal["person", "celebrity", "creator", "exclude"]


class ClipGroupLabelIn(ClipExportIn):
    start_frame: StrictInt = Field(ge=0)
    end_frame: StrictInt = Field(gt=0)
    category: GroupCategory | None
    person: str | None = Field(default=None, max_length=64)


class ClipGroupMatch(BaseModel):
    source_id: int
    original_name: str
    first_shot: int
    last_shot: int


class ClipGroupOut(ClipShotRange):
    speech_ratio: float
    start_score: float | None
    end_score: float | None
    start_check: float | None
    end_check: float | None
    inner_score: float | None
    cues: list[str]
    opening: str
    closing: str
    category: GroupCategory | None
    person: str | None
    matches: list[ClipGroupMatch]


class ClipGroupsOut(BaseModel):
    version: int
    status: ClipStatus | Literal["disabled", "skipped", "missing"]
    progress: int = 0
    message: str | None = None
    stale: bool = False
    editable: bool = False
    groups: list[ClipGroupOut] = Field(default_factory=list)
    sections: list[ClipOriginal] = Field(default_factory=list)
    one_takes: list[ClipShotRange] = Field(default_factory=list)
    actions: list[ClipActionSequence | ClipShotRange] = Field(default_factory=list)
