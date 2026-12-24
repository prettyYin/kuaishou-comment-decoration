"""Private replacement search for complete, independently usable makeup shots."""
from __future__ import annotations

from collections.abc import Iterable

from app.schemas.clip_lab import (
    ClipPortraitChoices, ClipPortraitOption, ClipPortraitUnit, ClipPortraitWithheld,
)
from app.services import clip_originals
from app.services.clip_actions import PORTRAIT_CATEGORY, material_units
from app.services.clip_lab_storage import read_times


def portraits(db, source, revision) -> list[ClipPortraitUnit]:
    """Use the effective library cuts, including private corrections and folded shots."""
    protected = clip_originals.ranges(db, source, revision)
    barriers = {f for span in protected for f in (span.start_frame, span.end_frame)}
    whole_only = [span for span in protected if span.kind != "kol"]
    units = [u for u in material_units(source, revision, barriers)
             if u["category"][0] == PORTRAIT_CATEGORY and not any(
                 span.start_frame < u["end_frame"] and u["start_frame"] < span.end_frame for span in whole_only)]
    if not units:
        return []
    times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
    return [
        ClipPortraitUnit(
            brand_id=source.brand_id, spu_id=source.spu_id, source_id=source.id, version=revision.version,
            name=u["name"], subtype=u["category"][1], family_key=u["family_key"],
            origin_key=u.get("origin_key"), origin_candidates=u.get("origin_candidates", []),
            first_shot=u["first_shot"], last_shot=u["last_shot"],
            start_frame=u["start_frame"], end_frame=u["end_frame"],
            duration_ms=round(times[u["end_frame"]] - times[u["start_frame"]]),
        ) for u in units
    ]


def _origins(unit: ClipPortraitUnit) -> set[str]:
    # Possible matches can prevent a duplicate, but never prove provenance.
    return {unit.origin_key} if unit.origin_key else set(unit.origin_candidates)


def choices(target: ClipPortraitUnit, library: Iterable[ClipPortraitUnit], *,
            used: Iterable[ClipPortraitUnit] = ()) -> ClipPortraitChoices:
    """Rank distinct originals first. Only alternatives are eligible for automatic selection."""
    def in_scope(unit):
        return (unit.brand_id, unit.spu_id) == (target.brand_id, target.spu_id)

    def rank(unit):
        return (not unit.origin_key, unit.subtype != target.subtype, abs(unit.duration_ms - target.duration_ms),
                unit.source_id, unit.start_frame, unit.end_frame)

    used_families, used_origins = set(), set()
    for unit in used:
        if in_scope(unit):
            used_families.add(unit.family_key)
            used_origins.update(_origins(unit))

    result = ClipPortraitChoices(target=target)
    target_origins = _origins(target)
    by_origin: dict[str, ClipPortraitOption] = {}
    preferred_families, preferred_origins = set(), set()
    for unit in sorted(filter(in_scope, library), key=rank):
        if (unit.source_id == target.source_id and unit.start_frame < target.end_frame
                and target.start_frame < unit.end_frame):
            continue
        if target.origin_key and unit.origin_key == target.origin_key:
            result.same_origin.append(unit)
            continue
        origins = _origins(unit)
        if unit.family_key == target.family_key or target_origins & origins:
            reason = "similar"
        elif unit.family_key in used_families or origins & used_origins:
            reason = "already_used"
        elif unit.origin_key in by_origin:
            by_origin[unit.origin_key].other_edits.append(unit)
            continue
        elif unit.family_key in preferred_families or origins & preferred_origins:
            reason = "similar"
        else:
            option = ClipPortraitOption(preferred=unit)
            if unit.origin_key:
                by_origin[unit.origin_key] = option
            preferred_families.add(unit.family_key)
            preferred_origins.update(origins)
            if target.origin_key and unit.origin_key:
                result.alternatives.append(option)
            else:
                result.visual_candidates.append(option)
            continue
        result.withheld.append(ClipPortraitWithheld(unit=unit, reason=reason))
    return result
