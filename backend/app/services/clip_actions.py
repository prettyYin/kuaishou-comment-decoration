"""Local, product-scoped demonstration names and groups. Shot cuts stay immutable."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from pydantic import BaseModel, Field

from app.models import ClipRevision, ClipSource
from app.services.clip_action_names import add_library_names
from app.services.clip_engine import RESIDUAL_FRAMES
from app.services.clip_lab_storage import media_path
from app.services.clip_thumbnails import MANIFEST, sheet_name

LOG = logging.getLogger(__name__)
ENGINE = "action-v1"
MAX_DISTANCE = 128  # At most one quarter of the two 256-bit hashes may differ.
FRAME_DISTANCE = 40  # At least one view must still closely match the example.
ANCHOR_DISTANCE = 92
LABEL_MARGIN = 18


class Action(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    stage: int = Field(ge=1, le=3)  # apply, blend, result
    name: str = Field(min_length=1, max_length=80)


class Example(Action):
    signature: str = Field(pattern=r"^[0-9a-f]{128}$")
    # Indices are local to a single compiled product vocabulary.
    display_sets: list[int] = Field(default_factory=list)


class DemoPart(BaseModel):
    selling_point: str = Field(min_length=1, max_length=40)
    signatures: list[str] = Field(min_length=2)


class DemoSequence(BaseModel):
    parts: list[DemoPart] = Field(min_length=2)


def examples_path(brand_id: int, spu_id: int) -> Path:
    return media_path(f"ActionExamples/{brand_id}/{spu_id}/{ENGINE}.json")


def publish(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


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
            # Avoid the usual title, subtitle and corner-mark areas.
            top, left = r * h, c * w
            crop = image[top + round(.17 * h):top + round(.72 * h), left + w // 18:left + w - w // 18]
            pair.append(cv2.resize(crop, (128, 141), interpolation=cv2.INTER_AREA))
        yield shot, pair


def signature(pair) -> str:
    bits = []
    for crop in pair:
        small = cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA)
        bits.append(cv2.dct(np.float32(small))[:16, :16] > 0)
    return np.packbits(bits).tobytes().hex()


def _recognize(key: int, bank: list[tuple[int, Action]]) -> tuple[int, int, Action | None]:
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


def recurring_views(work: Path, bounds: list[int], pairs: list[tuple[int, int]]) -> bool:
    """Verify zero-based shot pairs independently of any product action vocabulary."""
    wanted = {i for pair in pairs for i in pair}
    try:
        features = {n - 1: list(_features(images)) for n, images in samples(work, bounds) if n - 1 in wanted}
    except (OSError, KeyError, IndexError, ValueError, TypeError, ZeroDivisionError, cv2.error):
        LOG.warning("推荐段边界缩略图不可用，保留口播区间", exc_info=True)
        return False
    return all(_continuous(features.get(i, []), features.get(j, [])) for i, j in pairs)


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
    if a.name.endswith("展示美好"):
        if b.stage != 3 or b.name != "展示美好":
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
    if len(words) < 2 and words != ["展示美好"]:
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


def classify(work: Path, bounds: list[int], examples: list[Example], barriers: set[int],
             sequences: list[DemoSequence] | None = None) -> list[dict]:
    if not examples:
        return []
    bank = [(int(e.signature, 16), Action.model_validate(e.model_dump())) for e in examples]
    memberships = {int(e.signature, 16): frozenset(e.display_sets) for e in examples
                   if e.display_sets and (e.stage == 3 and e.name == "展示美好"
                                          or e.stage == 2 and e.name.endswith("_展示美好"))}
    known, unmatched = {}, {}
    for shot, pair in samples(work, bounds):
        distance, ref, action = _recognize(int(signature(pair), 16), bank)
        if action is not None:
            sets = memberships.get(ref, frozenset()) if distance <= ANCHOR_DISTANCE else frozenset()
            known[shot] = Match(shot, bounds[shot - 1], bounds[shot], action, distance,
                                list(_features(pair)), ref, sets)
        elif memberships and distance > MAX_DISTANCE:
            # Do not override a competing action label with contextual inference.
            unmatched[shot] = pair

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
    return groups


def material_groups(source: ClipSource, revision: ClipRevision, barriers: set[int]) -> list[dict]:
    """Keep names, selling points and matching evidence private. Publish only ranges."""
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
        identity = dict(engine=ENGINE, grouping=3, naming=1, brand_id=source.brand_id, spu_id=source.spu_id,
                        source_id=source.id, version=revision.version, bounds=bounds,
                        barriers=sorted(barriers), atlas=manifest.stat().st_mtime_ns,
                        examples=hashlib.sha256(raw).hexdigest())
        index = work / f"{ENGINE}-{revision.version}.json"
        if index.is_file():
            try:
                stored = json.loads(index.read_bytes())
                if stored["identity"] == identity:
                    return stored["groups"]
            except (ValueError, KeyError, TypeError):
                pass
        data = json.loads(raw)
        if (data["brand_id"], data["spu_id"]) != (source.brand_id, source.spu_id):
            return []
        groups = classify(work, bounds, [Example.model_validate(e) for e in data["examples"]], barriers,
                          [DemoSequence.model_validate(seq) for seq in data.get("sequences", [])])
        publish(index, dict(identity=identity, groups=groups))
        return groups
    except (OSError, KeyError, IndexError, ValueError, TypeError, ZeroDivisionError, cv2.error):
        LOG.warning("动作索引不可用，保留单镜和推荐段", exc_info=True)
        return []
