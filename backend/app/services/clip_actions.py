"""Local, product-scoped demonstration names and groups. Shot cuts stay immutable."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, TypeVar
from uuid import uuid4

import cv2
import numpy as np
from pydantic import BaseModel, Field, model_validator

from app.models import ClipRevision, ClipSource
from app.services.clip_action_names import add_library_names
from app.services.clip_engine import RESIDUAL_FRAMES
from app.services.clip_lab_storage import media_path
from app.services.clip_thumbnails import MANIFEST, sheet_name

LOG = logging.getLogger(__name__)
ENGINE = "action-v1"
PORTRAIT_CATEGORY = "爆款美好妆造"
MAX_DISTANCE = 128  # At most one quarter of the two 256-bit hashes may differ.
FRAME_DISTANCE = 40  # At least one view must still closely match the example.
ANCHOR_DISTANCE = 92
LABEL_MARGIN = 18
Label = TypeVar("Label")
Signature = Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]
Word = Annotated[str, Field(min_length=1, max_length=40)]


class Action(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    stage: int = Field(ge=1, le=3)  # apply, blend, result
    name: str = Field(min_length=1, max_length=80)


class Example(Action):
    signature: Signature
    # Indices are local to a single compiled product vocabulary.
    display_sets: list[int] = Field(default_factory=list)


class DemoPart(BaseModel):
    selling_point: str = Field(min_length=1, max_length=40)
    signatures: list[str] = Field(min_length=2)


class DemoSequence(BaseModel):
    parts: list[DemoPart] = Field(min_length=2)


class Portrait(BaseModel):
    """One visual pattern. A creator's original can contain several such patterns."""
    family_key: Word
    subtype: Literal["状态展示", "妆前妆后"]
    scene: Word
    actions: list[Word] = Field(min_length=1)
    keywords: list[Word] = Field(default_factory=list)


class PortraitOrigin(BaseModel):
    """Developer-confirmed use of a creator's original in one finished video."""
    origin_key: Word
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)


class PortraitExample(Portrait):
    # A second edit may have a different midpoint even when its first frame is identical.
    variants: list[list[Signature]] = Field(min_length=1)
    origins: list[PortraitOrigin] = Field(default_factory=list)

    @model_validator(mode="after")
    def complete_variants(self):
        if any(len(row) != len(self.actions) for row in self.variants):
            raise ValueError(f"每条{PORTRAIT_CATEGORY}样本须按顺序覆盖全部子镜")
        return self


class PortraitCut(BaseModel):
    """Developer-reviewed boundary for two single units on one exact source interval."""
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original: tuple[int, int, int]
    boundary: int
    signatures: tuple[Signature, Signature]


def examples_path(brand_id: int, spu_id: int) -> Path:
    return media_path(f"ActionExamples/{brand_id}/{spu_id}/{ENGINE}.json")


def publish(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def action_crop(frame):
    """Omit the usual title, subtitle and corner-mark areas."""
    h, w = frame.shape
    crop = frame[round(.17 * h):round(.72 * h), w // 18:w - w // 18]
    return cv2.resize(crop, (128, 141), interpolation=cv2.INTER_AREA)


def samples(work: Path, bounds: list[int]):
    """Read only the aligned first and middle thumbnails. Never borrow adjacent shots."""
    info = json.loads((work / MANIFEST).read_bytes())
    columns, rows = info["columns"], info["rows"]
    positions = {f: i for i, f in enumerate(info["frames"])}
    page = None
    for shot, (start, end) in enumerate(zip(bounds, bounds[1:]), 1):
        middle = (start + end - 1) // 2
        if end - start <= RESIDUAL_FRAMES or start not in positions or middle not in positions:
            continue
        pair = []
        for frame in (start, middle):
            sheet, slot = divmod(positions[frame], rows * columns)
            if page != sheet:
                data = np.fromfile(work / sheet_name(sheet), np.uint8)
                image = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
                if image is None:
                    raise ValueError("缩略图读取失败")
                page = sheet
                h, w = image.shape[0] // rows, image.shape[1] // columns
            r, c = divmod(slot, columns)
            top, left = r * h, c * w
            pair.append(action_crop(image[top:top + h, left:left + w]))
        yield shot, pair


def signature(pair) -> str:
    bits = []
    for crop in pair:
        small = cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA)
        bits.append(cv2.dct(np.float32(small))[:16, :16] > 0)
    return np.packbits(bits).tobytes().hex()


def _recognize(key: int, bank: list[tuple[int, Label]]) -> tuple[int, int, Label | None]:
    """Keep the nearest distance to distinguish novel views from ambiguous labels."""
    distances = [((key ^ ref).bit_count(), ref, action) for ref, action in bank]
    distance, ref, best = min(distances, key=lambda item: item[0])
    first = ((key ^ ref) >> 256).bit_count()
    if (distance > MAX_DISTANCE or min(first, distance - first) > FRAME_DISTANCE
            or any(d < distance + LABEL_MARGIN and action != best for d, _, action in distances)):
        return distance, ref, None
    return distance, ref, best


def _features(pair):
    sift = cv2.SIFT_create(nfeatures=90, contrastThreshold=.018)
    for frame in pair:
        points, desc = sift.detectAndCompute(frame, None)
        if len(points) >= 6:
            yield np.float32([p.pt for p in points]), desc


def _continuous(left, right, *, strict=False) -> bool:
    """Require spatially distributed local matches agreeing on one camera transform."""
    matcher = cv2.BFMatcher()
    for x, a in left:
        for y, b in right:
            pairs = [m for m, n in matcher.knnMatch(a, b, k=2) if m.distance < .75 * n.distance]
            if len(pairs) < 6:
                continue
            p = x[[m.queryIdx for m in pairs]]
            q = y[[m.trainIdx for m in pairs]]
            transform, inliers = cv2.estimateAffinePartial2D(p, q, ransacReprojThreshold=3.)
            if (transform is None or not .62 <= transform[0, 0] <= 1.5
                    or abs(transform[0, 1]) > .5 or np.linalg.norm(transform[:, 2]) > 75):
                continue
            matched = p[inliers.ravel() == 1]
            # Discard duplicates at different scales, static logos and edge-only backgrounds.
            center = matched[(abs(matched[:, 0] - 64) < 44) & (abs(matched[:, 1] - 70) < 55)]
            # Inferring a new pose requires substantially more central evidence
            # than merely validating two already classified steps.
            required = (8, 12, 32) if strict else (3, 6, 20)
            if (len(center) >= required[0] and len(np.unique(matched // 6, axis=0)) >= required[1]
                    and np.ptp(matched, axis=0).min() >= required[2]):
                return True
    return False


def recurring_views(work: Path, bounds: list[int], pairs: list[tuple[int, int]], *, any_pair=False) -> bool:
    """Verify zero-based shot pairs independently of any product action vocabulary."""
    wanted = {i for pair in pairs for i in pair}
    try:
        features = {n - 1: list(_features(images)) for n, images in samples(work, bounds) if n - 1 in wanted}
    except (OSError, KeyError, IndexError, ValueError, TypeError, ZeroDivisionError, cv2.error):
        LOG.warning("推荐段边界缩略图不可用，保留口播区间", exc_info=True)
        return False
    return (any if any_pair else all)(_continuous(features.get(i, []), features.get(j, [])) for i, j in pairs)


@dataclass
class Match:
    shot: int
    start: int
    end: int
    action: Action
    distance: int | None
    features: list
    reference: int | None
    display_sets: frozenset[int]


def _display_pose(shot: int, bounds: list[int], pair, known: dict[int, Match],
                  barriers: set[int], run: list[Match]) -> Match | None:
    """Require independent visual evidence from directly recognized shots."""
    features = None
    for i, j in ((shot - 2, shot - 1), (shot - 1, shot + 1), (shot + 1, shot + 2)):
        a, b = known.get(i), known.get(j)
        if not a or not b or a.reference == b.reference:
            continue
        shared = a.display_sets & b.display_sets
        if (not shared or a.action.category != b.action.category or b.action.stage != 3
                or (a.action.stage == 2 and shot < i)):
            continue
        if any(f in barriers for f in bounds[min(i, shot):max(j, shot)]):
            continue
        if features is None:
            features = list(_features(pair))
        if all(_continuous(m.features, features, strict=True) for m in (a, b)):
            action = Action(category=a.action.category, stage=3, name="展示美好")
            return Match(shot, bounds[shot - 1], bounds[shot], action, None, features, None, shared)

    # Fingers often obscure the face in a blend-to-result shot. Only extend
    # an explicitly taught transition, with evidence from the same open run.
    if len(run) < 3 or bounds[shot - 1] in barriers:
        return None
    before, blend, result = run[-3:]
    if (result.shot != shot - 1 or not result.display_sets or result.reference is None
            or not result.action.name.endswith("_展示美好")
            or len({m.reference for m in run[-3:]}) < 3
            or any(m.distance is None or m.distance > ANCHOR_DISTANCE for m in (before, blend))):
        return None
    if features is None:
        features = list(_features(pair))
    if (_continuous(result.features, features)
            and all(_continuous(m.features, features, strict=True) for m in (before, blend))):
        action = Action(category=result.action.category, stage=3, name="展示美好")
        return Match(shot, bounds[shot - 1], bounds[shot], action, None, features, None, result.display_sets)
    return None


def _follows(run: list[Match], current: Match, barriers: set[int]) -> bool:
    previous = run[-1]
    a, b = previous.action, current.action
    if (previous.end != current.start or current.start in barriers
            or a.category != b.category or a.stage > b.stage):
        return False
    result = a.name.rsplit("_", 1)[-1]
    if result in ("展示美好", "痛点展示"):
        if b.stage != 3 or b.name != result:
            return False
        if previous.display_sets and current.display_sets:
            return bool(previous.display_sets & current.display_sets)
        return _continuous(previous.features, current.features, strict=True)
    # A hand or powder puff can obscure the face. The previous two accepted
    # shots may corroborate the view, but never bridge an unclassified shot.
    return any(_continuous(m.features, current.features) for m in reversed(run[-2:]))


def _group(run: list[Match]) -> dict | None:
    if len(run) < 2 or not any(m.distance is not None and m.distance <= ANCHOR_DISTANCE for m in run):
        return None
    words = []
    children = []
    for m in run:
        for word in m.action.name.split("_"):
            if not words or words[-1] != word:
                words.append(word)
        children.append(dict(shot=m.shot, start_frame=m.start, end_frame=m.end,
                             name=m.action.name, distance=m.distance))
    if len(words) < 2 and words not in (["展示美好"], ["痛点展示"]):
        return None
    return dict(first_shot=run[0].shot, last_shot=run[-1].shot,
                start_frame=run[0].start, end_frame=run[-1].end,
                category=["使用演示", run[0].action.category], name="_".join(words), children=children)


def _sequences(groups: list[dict], known: dict[int, Match], barriers: set[int],
               sequences: list[DemoSequence]) -> list[dict]:
    """Keep complete action groups as parts. Never join on a shared backdrop alone."""
    if not sequences:
        return groups
    # Compare ordered visual references, without source numbers or absolute times.
    keys = []
    for group in groups:
        refs = [known.get(c["shot"]) for c in group["children"]]
        keys.append([f"{m.reference:0128x}" if m and m.reference is not None
                     and m.distance is not None and m.distance <= ANCHOR_DISTANCE else None for m in refs])
    patterns = [([p.signatures for p in seq.parts], seq.parts)
                for seq in sorted(sequences, key=lambda s: len(s.parts), reverse=True)]
    out = []
    i = 0
    while i < len(groups):
        for pattern, labels in patterns:
            end = i + len(pattern)
            if keys[i:end] != pattern:
                continue
            parts = groups[i:end]
            if any(a["end_frame"] != b["start_frame"] or b["start_frame"] in barriers
                   for a, b in zip(parts, parts[1:])):
                continue
            out.append(dict(first_shot=parts[0]["first_shot"], last_shot=parts[-1]["last_shot"],
                            start_frame=parts[0]["start_frame"], end_frame=parts[-1]["end_frame"],
                            category=["使用演示", "连续演示"], name="_".join(g["name"] for g in parts),
                            children=[c for g in parts for c in g["children"]],
                            parts=[dict(g, selling_point=p.selling_point) for g, p in zip(parts, labels)]))
            i = end
            break
        else:
            out.append(groups[i])
            i += 1
    return out


def _portraits(views: dict, bounds: list[int], barriers: set[int],
               portraits: list[PortraitExample], corrections: list[PortraitCut]) -> list[dict]:
    """Accept a complete, explicitly taught sequence. Adjacent singles stay independent."""
    # Reuse a private boundary only while both original shots still exist.
    effective = bounds.copy()
    adjusted = {}
    for cut in corrections:
        start, old, end = cut.original
        if old not in bounds or old in barriers or not start < cut.boundary < end:
            continue
        i = bounds.index(old)
        if bounds[i - 1:i + 2] == [start, old, end] and i in views and i + 1 in views:
            effective[i] = cut.boundary
            adjusted.update((n, int(sig, 16)) for n, sig in enumerate(cut.signatures, i))

    bank = [(int(sig, 16), (i, step)) for i, p in enumerate(portraits)
            for variant in p.variants for step, sig in enumerate(variant)]
    matched = {}
    for shot, (key, _) in views.items():
        distance, _, label = _recognize(adjusted.get(shot, key), bank)
        if label is not None and distance <= ANCHOR_DISTANCE:
            matched[shot] = (*label, distance)

    units = []
    for first, (index, step, _) in matched.items():
        if step:
            continue
        portrait = portraits[index]
        last = first + len(portrait.actions) - 1
        if any(f in barriers for f in bounds[first:last]):
            continue
        if any(matched.get(first + j, ())[:2] != (index, j) for j in range(len(portrait.actions))):
            continue
        if last > first:
            if any(n in adjusted for n in range(first, last + 1)):
                continue
            features = [list(_features(views[n][1])) for n in range(first, last + 1)]
            if not all(_continuous(a, b) for a, b in zip(features, features[1:])):
                continue
        children = [dict(shot=n, start_frame=bounds[n - 1], end_frame=bounds[n],
                         name=action, distance=matched[n][2])
                    for n, action in enumerate(portrait.actions, first)]
        title = "_".join([portrait.scene, *portrait.actions])
        unit = dict(first_shot=first, last_shot=last, start_frame=effective[first - 1], end_frame=effective[last],
                    category=[PORTRAIT_CATEGORY, portrait.subtype], family_key=portrait.family_key, name=title,
                    children=children if last > first else [])
        if first == last:
            unit["distance"] = matched[first][2]
        if first in adjusted:
            unit["review_range"] = [bounds[first - 1], bounds[first]]
        add_library_names(unit)
        unit["search_terms"] = list(dict.fromkeys([PORTRAIT_CATEGORY, *unit["search_terms"], *portrait.keywords]))
        units.append(unit)
    return units


def classify(work: Path, bounds: list[int], examples: list[Example], barriers: set[int],
             sequences: list[DemoSequence] | None = None, portraits: list[PortraitExample] | None = None,
             portrait_cuts: list[PortraitCut] | None = None) -> list[dict]:
    if not examples and not portraits:
        return []
    bank = [(int(e.signature, 16), Action.model_validate(e.model_dump())) for e in examples]
    memberships = {int(e.signature, 16): frozenset(e.display_sets) for e in examples
                   if e.display_sets and (e.stage == 3 and e.name == "展示美好"
                                          or e.stage == 2 and e.name.endswith("_展示美好"))}
    known, unmatched, views = {}, {}, {}
    for shot, pair in samples(work, bounds):
        key = int(signature(pair), 16)
        distance, ref, action = _recognize(key, bank) if bank else (MAX_DISTANCE + 1, None, None)
        if action is not None:
            sets = memberships.get(ref, frozenset()) if distance <= ANCHOR_DISTANCE else frozenset()
            known[shot] = Match(shot, bounds[shot - 1], bounds[shot], action, distance,
                                list(_features(pair)), ref, sets)
        elif distance > MAX_DISTANCE:
            # Do not override a competing action label with contextual inference.
            if portraits:
                views[shot] = (key, pair)
            if memberships:
                unmatched[shot] = pair

    units = _portraits(views, bounds, barriers, portraits, portrait_cuts or []) if portraits else []
    for unit in units:
        for shot in range(unit["first_shot"], unit["last_shot"] + 1):
            unmatched.pop(shot, None)

    groups, run = [], []
    for shot in range(1, len(bounds)):
        current = known.get(shot)
        if shot in unmatched:
            current = _display_pose(shot, bounds, unmatched[shot], known, barriers, run)
        if current is None:
            continue
        if run and not _follows(run, current, barriers):
            if group := _group(run):
                groups.append(group)
            run = []
        run.append(current)
    if group := _group(run):
        groups.append(group)
    groups = _sequences(groups, known, barriers, sequences or [])
    for group in groups:
        add_library_names(group)
    return sorted([*groups, *units], key=lambda item: item["start_frame"])


def _link_portrait_origins(units: list[dict], portraits: list[PortraitExample], digest: str | None) -> None:
    """A visual match can suggest an original, but only the approved interval confirms it."""
    by_family = {p.family_key: p.origins for p in portraits if p.origins}
    for unit in units:
        origins = by_family.get(unit.get("family_key"))
        if not origins:
            continue
        for ref in origins:
            if (ref.content_sha256 == digest and ref.start_frame == unit["start_frame"]
                    and ref.end_frame == unit["end_frame"]):
                unit["origin_key"] = ref.origin_key
                break
        else:
            unit["origin_candidates"] = sorted({ref.origin_key for ref in origins})


def material_units(source: ClipSource, revision: ClipRevision, barriers: set[int]) -> list[dict]:
    """Private material index. Retain every occurrence, including independent single shots."""
    try:
        bank = examples_path(source.brand_id, source.spu_id)
        if not bank.is_file() or not source.work_key:
            return []
        work = media_path(source.work_key)
        manifest = work / MANIFEST
        if not manifest.is_file():
            return []
        raw = bank.read_bytes()
        bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
        digest = getattr(source, "content_sha256", None)
        identity = dict(engine=ENGINE, grouping=6, naming=4, origins=1, brand_id=source.brand_id, spu_id=source.spu_id,
                        source_sha256=digest,
                        source_id=source.id, version=revision.version, bounds=bounds,
                        barriers=sorted(barriers), atlas=manifest.stat().st_mtime_ns,
                        examples=hashlib.sha256(raw).hexdigest())
        index = work / f"{ENGINE}-{revision.version}.json"
        if index.is_file():
            try:
                stored = json.loads(index.read_bytes())
                if stored["identity"] == identity:
                    return stored["units"]
            except (ValueError, KeyError, TypeError):
                pass
        data = json.loads(raw)
        if (data["brand_id"], data["spu_id"]) != (source.brand_id, source.spu_id):
            return []
        cuts = [PortraitCut.model_validate(row) for row in data.get("portrait_cuts", [])]
        portraits = [PortraitExample.model_validate(p) for p in data.get("portraits", [])]
        units = classify(work, bounds, [Example.model_validate(e) for e in data["examples"]], barriers,
                         [DemoSequence.model_validate(seq) for seq in data.get("sequences", [])],
                         portraits, [cut for cut in cuts if cut.content_sha256 == digest])
        if data.get("sections"):
            from app.services import clip_sections
            units = clip_sections.apply(units, clip_sections.recognized(source, revision), bounds, barriers)
        _link_portrait_origins(units, portraits, digest)
        publish(index, dict(identity=identity, units=units))
        return units
    except (OSError, KeyError, IndexError, ValueError, TypeError, ZeroDivisionError, cv2.error):
        LOG.warning("动作索引不可用，保留单镜和推荐段", exc_info=True)
        return []


def material_groups(source: ClipSource, revision: ClipRevision, barriers: set[int]) -> list[dict]:
    """Only multi-shot ranges need a fold in the review UI."""
    return [g for g in material_units(source, revision, barriers) if g["first_shot"] < g["last_shot"]]
