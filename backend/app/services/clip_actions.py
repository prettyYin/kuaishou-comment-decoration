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


def _recognize(pair, bank: list[tuple[int, Action]]):
    """Nearest two-frame perceptual hash, with a margin against conflicting labels."""
    key = int(signature(pair), 16)
    distances = [((key ^ ref).bit_count(), key ^ ref, action) for ref, action in bank]
    distance, diff, best = min(distances, key=lambda item: item[0])
    first = (diff >> 256).bit_count()
    if distance > MAX_DISTANCE or min(first, distance - first) > FRAME_DISTANCE:
        return None
    if any(d < distance + LABEL_MARGIN and action != best for d, _, action in distances):
        return None
    return best, distance


def _features(pair):
    sift = cv2.SIFT_create(nfeatures=90, contrastThreshold=.018)
    for frame in pair:
        points, desc = sift.detectAndCompute(frame, None)
        if len(points) >= 6:
            yield np.float32([p.pt for p in points]), desc


def _continuous(left, right) -> bool:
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
            if len(center) >= 3 and len(np.unique(matched // 6, axis=0)) >= 6 and np.ptp(matched, axis=0).min() >= 20:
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
    distance: int
    features: list


def _follows(run: list[Match], current: Match, barriers: set[int]) -> bool:
    previous = run[-1]
    a, b = previous.action, current.action
    # A hand or powder puff can obscure the face. The previous two accepted
    # shots may corroborate the view, but never bridge an unclassified shot.
    return (previous.end == current.start and current.start not in barriers
            and a.category == b.category and a.stage <= b.stage
            and not a.name.endswith("展示美好")
            and any(_continuous(m.features, current.features) for m in reversed(run[-2:])))


def _group(run: list[Match]) -> dict | None:
    if len(run) < 2 or min(m.distance for m in run) > ANCHOR_DISTANCE:
        return None
    words = []
    children = []
    for m in run:
        for word in m.action.name.split("_"):
            if not words or words[-1] != word:
                words.append(word)
        children.append(dict(shot=m.shot, start_frame=m.start, end_frame=m.end,
                             name=m.action.name, distance=m.distance))
    if len(words) < 2:
        return None
    return dict(first_shot=run[0].shot, last_shot=run[-1].shot,
                start_frame=run[0].start, end_frame=run[-1].end,
                category=["使用演示", run[0].action.category], name="_".join(words), children=children)


def classify(work: Path, bounds: list[int], examples: list[Example], barriers: set[int]) -> list[dict]:
    if not examples:
        return []
    bank = [(int(e.signature, 16), Action.model_validate(e.model_dump())) for e in examples]
    groups, run = [], []
    for shot, pair in samples(work, bounds):
        result = _recognize(pair, bank)
        if result is None:
            continue
        current = Match(shot, bounds[shot - 1], bounds[shot], *result, list(_features(pair)))
        if run and not _follows(run, current, barriers):
            if group := _group(run):
                groups.append(group)
            run = []
        run.append(current)
    if group := _group(run):
        groups.append(group)
    return groups


def material_groups(source: ClipSource, revision: ClipRevision, barriers: set[int]) -> list[dict]:
    """The private index keeps names, provenance and child spans. The API exposes spans only."""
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
        identity = dict(engine=ENGINE, brand_id=source.brand_id, spu_id=source.spu_id,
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
        groups = classify(work, bounds, [Example.model_validate(e) for e in data["examples"]], barriers)
        publish(index, dict(identity=identity, groups=groups))
        return groups
    except (OSError, KeyError, IndexError, ValueError, TypeError, ZeroDivisionError, cv2.error):
        LOG.warning("动作索引不可用，保留单镜和推荐段", exc_info=True)
        return []
