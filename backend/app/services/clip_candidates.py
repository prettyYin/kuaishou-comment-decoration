"""Read-only replacement planning. Eligibility is independent of search-group membership."""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from app.models import ClipAsset
from app.services.clip_engine import RESIDUAL_FRAMES


@dataclass(frozen=True)
class View:
    asset: ClipAsset
    segment: int | None = None

    @property
    def profile(self):
        return self.asset.profile or {}

    @property
    def span(self):
        return self.profile["spans"][self.segment] if self.segment is not None else None

    @property
    def start(self):
        return self.span["start"] if self.span else self.asset.start_frame

    @property
    def end(self):
        return self.span["end"] if self.span else self.asset.end_frame

    @property
    def duration(self):
        return self.span["duration_ms"] if self.span else self.asset.duration_ms

    def field(self, name):
        return set((self.span or self.profile).get(name, []))

    def copies(self):
        # Map a clipped local interval back to the confirmed common footage's clock.
        for c in self.profile.get("copies", []):
            a, b = max(c["start"], self.start), min(c["end"], self.end)
            if a < b:
                delta = c["offset"] - c["start"]
                yield c["token"], a + delta, b + delta

    def media(self):
        if not self.span:
            return self.asset
        slices = [[mid, max(a, self.start), min(b, self.end)] for mid, a, b in self.asset.slices
                  if a < self.end and b > self.start]
        return SimpleNamespace(id=self.asset.id, revision_id=self.asset.revision_id, slices=slices)


def segments(asset):
    for i, span in enumerate((asset.profile or {}).get("spans", [])):
        if span["uses"] and span["end"] - span["start"] > RESIDUAL_FRAMES:
            yield View(asset, i)


def overlap(left: View, right: View):
    if (left.asset.source_id == right.asset.source_id
            and left.start < right.end and right.start < left.end):
        return True
    return any(t == u and a < d and c < b for t, a, b in left.copies() for u, c, d in right.copies())


@dataclass
class Matches:
    choices: list[View]
    reason: str | None = None


class Pool:
    def __init__(self, assets):
        self.views = []
        self.copies = {}
        for asset in assets:
            if asset.kind not in ("shot", "demo", "part") or asset.family_key or not asset.profile:
                continue
            view = View(asset)
            self.views.extend([view, *segments(asset)])
            if asset.kind == "shot":
                self.copies.setdefault(asset.source_id, []).extend(view.copies())

    def find(self, target: View, *, keep=True, local=False, required=(), duration=None):
        if not target.field("uses"):
            return Matches([], "待开发者确认用途")
        if target.profile["speech"]:
            return Matches([], "出镜口播需保留原声与口型")
        if local and not target.profile["scene"]:
            return Matches([], "相邻画面连续性待确认，建议整组替换")
        needs = target.field("requires").union(required)
        used = self.copies.get(target.asset.source_id, [])
        excluded = {}
        result = []
        for candidate in self.views:
            if ((candidate.asset.id, candidate.segment) == (target.asset.id, target.segment)
                    or candidate.asset.spu_id != target.asset.spu_id
                    or not target.field("uses").intersection(candidate.field("uses"))):
                continue
            if overlap(target, candidate):
                reason = "同源或区间重叠"
            elif candidate.profile["role"] != target.profile["role"] or candidate.profile["speech"]:
                reason = "画面主旨或口型不符"
            elif not needs.issubset(candidate.field("features")):
                reason = "缺少口播明确要求的动作或卖点"
            elif local and target.profile["scene"] != candidate.profile["scene"]:
                reason = "相邻画面不连续，建议整组替换"
            elif keep and (target.asset.source_id == candidate.asset.source_id or any(
                    t == u and a < d and c < b for t, a, b in candidate.copies() for u, c, d in used)):
                reason = "本片其他位置已有相同画面"
            elif candidate.duration < (duration or target.duration):
                reason = "可用画面时长不足"
            else:
                result.append(candidate)
                continue
            excluded[reason] = None
        if result:
            # Prefer a complete unit. Do not suppress visually similar, independently shot variants.
            result.sort(key=lambda v: (v.segment is not None,
                                       -len(v.field("uses") & target.field("uses")),
                                       v.duration, v.asset.id))
            return Matches(result)
        return Matches([], "、".join(excluded) or "暂无其他同用途素材")


def plan(pool, targets):
    """Reserve the scarcest positions first. Targets are disjoint positions of one source."""
    return allocate([pool.find(t, local=bool(t.profile.get("scene"))) for t in targets])


def allocate(options, conflict=overlap):
    """Preserve caller order while reserving scarce material first."""
    reserved, decisions = [], {}
    for index, matches in sorted(enumerate(options), key=lambda row: len(row[1].choices)):
        choice = next((v for v in matches.choices if not any(conflict(v, r) for r in reserved)), None)
        if choice:
            reserved.append(choice)
        reason = None if choice else matches.reason or "候选已分配给其他位置"
        decisions[index] = (choice, reason)
    return [decisions[i] for i in range(len(options))]
