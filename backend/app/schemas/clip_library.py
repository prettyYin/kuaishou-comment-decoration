from typing import Literal

from pydantic import BaseModel, Field, StrictInt


class LibraryItem(BaseModel):
    id: int
    created_by: int
    source_id: int
    original_name: str
    kind: Literal["one_take", "kol", "interview", "promo", "demo", "part", "shot", "fragment"]
    original: bool
    display_name: str
    category: str
    subtype: str | None
    person: str | None
    duration_ms: int
    first_shot: int
    last_shot: int
    start_frame: int
    end_frame: int
    usage_count: int = 0
    has_children: bool
    portrait: bool
    groups: list[str] = Field(default_factory=list)
    segment: int | None = None
    has_profile: bool = False
    continuous: bool = False


class LibraryPage(BaseModel):
    items: list[LibraryItem]
    total: int


class LibraryDetail(BaseModel):
    item: LibraryItem
    children: list[LibraryItem]
    matched_children: list[int]
    parent: LibraryItem | None
    boundaries_ms: list[float]
    segments: list[LibraryItem] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)


class LibraryCandidates(BaseModel):
    items: list[LibraryItem]
    reason: str | None
    requires: list[str]


class LibraryPlanRequest(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=200)


class LibraryDecision(BaseModel):
    asset_id: int
    replacement: LibraryItem | None
    reason: str | None


class LibraryPlan(BaseModel):
    decisions: list[LibraryDecision]
    replaced: int
    status: Literal["unchanged", "partial", "ready"]


class LibraryRelated(BaseModel):
    same_origin: list[LibraryItem]
    alternatives: list[list[LibraryItem]]


class LibraryImportItem(BaseModel):
    id: int
    source_id: int
    stage: Literal["analysis", "catalog"]
    can_review: bool
    original_name: str
    status: str
    count: int
    progress: int
    errors: list[str]


class LibraryRetry(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=200)
