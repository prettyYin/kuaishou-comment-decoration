"""Product-scoped developer examples for whole sections and ordered shot groups."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services import clip_actions as actions
from app.services.clip_action_names import add_library_names
from app.services.clip_lab_storage import media_path

LOG = logging.getLogger(__name__)
WHOLE_NAMES = {"kol": "KOL/KOC推荐", "one_take": "一镜到底", "interview": "街头采访", "promo": "福利促销"}


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int = Field(gt=0)
    version: int = Field(gt=0)
    first_shot: int = Field(gt=0)
    last_shot: int = Field(gt=0)
    kind: Literal["action", "one_take", "interview", "promo", "exclude"]
    names: list[actions.Word] = Field(default_factory=list)
    category: actions.Word | None = None
    role: Literal["positive", "pain", "contrast", "neutral"] = "neutral"
    speech: bool = False

    def compile(self, digest, bounds, fingerprint):
        a, b = self.first_shot, self.last_shot
        if not a <= b < len(bounds):
            raise ValueError("段落镜号越界")
        if self.kind == "action":
            if (len(self.names) != b-a+1 or not self.category
                    or self.category in (*WHOLE_NAMES.values(), actions.PORTRAIT_CATEGORY, "未分类")):
                raise ValueError("请为动作组逐镜提供名称，并填写独立的动作类别")
        elif (a == b) != (self.kind == "one_take"):
            raise ValueError("一镜到底须为单镜，其他段落须为多镜")
        signatures = [fingerprint(n) if bounds[n]-bounds[n-1] > actions.RESIDUAL_FRAMES else None
                      for n in range(a, b+1)]
        if not signatures[0] or not signatures[-1] or (self.kind == "action" and not all(signatures)):
            raise ValueError("段落首尾及动作镜头须有有效画面")
        return dict(self.model_dump(exclude={"source_id", "version", "first_shot", "last_shot"}),
                    digest=digest, bounds=bounds[a-1:b+1], signatures=signatures)


def _similar(left, right):
    x = int(left, 16) ^ int(right, 16)
    first = (x >> 256).bit_count()
    return x.bit_count() <= actions.ANCHOR_DISTANCE and max(first, x.bit_count()-first) <= 55


def _locate(row, digest, bounds, keys):
    cuts = row["bounds"]
    if row["digest"] == digest:
        # A cut edit on the annotated source must not silently reapply a stale label.
        if cuts[0] in bounds:
            i = bounds.index(cuts[0])
            if list(bounds[i:i+len(cuts)]) == cuts:
                yield i+1, i+len(cuts)-1
        return
    # Across uploads require both views of each meaningful shot, in order.
    # Tiny transition flashes may disappear. Keep those present in the new edit.
    expected = [s for s in row["signatures"] if s]
    shots = [n for n in range(1, len(bounds)) if bounds[n]-bounds[n-1] > actions.RESIDUAL_FRAMES]
    for i, first in enumerate(shots):
        window = shots[i:i+len(expected)]
        if len(window) < len(expected):
            break
        last = window[-1]
        if last-first+1-len(window) > len(cuts)-1-len(expected):
            continue
        if not .75 <= (bounds[last]-bounds[first-1]) / (cuts[-1]-cuts[0]) <= 1.33:
            continue
        if all(n in keys and _similar(ref, keys[n]) for n, ref in zip(window, expected)):
            yield first, last


def match(rows, digest, bounds, keys):
    hits = []
    for row in rows:
        for first, last in _locate(row, digest, bounds, keys):
            hits.append(dict(first_shot=first, last_shot=last, start_frame=bounds[first-1],
                             end_frame=bounds[last], exact=row["digest"] == digest,
                             **{k: row[k] for k in ("kind", "names", "category", "role", "speech")}))
    # Explicit corrections take precedence. Conflicting transfers are left unclassified.
    result = []
    for h in hits:
        if any(other != h and (other["exact"] or not h["exact"])
               and (other["kind"] == "action") == (h["kind"] == "action")
               and other["start_frame"] < h["end_frame"] and h["start_frame"] < other["end_frame"]
               for other in hits):
            continue
        if h not in result:
            result.append(h)
    return result


@lru_cache(maxsize=64)
def _recognize(bank, stamp, work, atlas, brand, product, digest, bounds):
    data = json.loads(bank.read_bytes())
    if (data["brand_id"], data["spu_id"]) != (brand, product) or not data.get("sections"):
        return []
    keys = {n: actions.signature(pair) for n, pair in actions.samples(work, list(bounds))}
    return match(data["sections"], digest, bounds, keys)


def recognized(source, revision):
    if not getattr(source, "work_key", None) or not getattr(source, "content_sha256", None):
        return []
    try:
        bank = actions.examples_path(source.brand_id, source.spu_id)
        work = media_path(source.work_key)
        if not bank.is_file() or not (work / actions.MANIFEST).is_file():
            return []
        return _recognize(bank, bank.stat().st_mtime_ns, work, (work / actions.MANIFEST).stat().st_mtime_ns,
                          source.brand_id, source.spu_id, source.content_sha256,
                          (0, *revision.cuts, source.stream_info["frame_count"]))
    except (OSError, ValueError, TypeError, KeyError, IndexError, actions.cv2.error):
        LOG.warning("无法读取段落样本，保留人工标注", exc_info=True)
        return []


def apply(units, recognized, bounds, barriers):
    for hit in recognized:
        a, b = hit["first_shot"], hit["last_shot"]
        if hit["kind"] != "action" or any(f in barriers for f in bounds[a:b]):
            continue
        overlaps = [u for u in units if u["first_shot"] <= b and u["last_shot"] >= a]
        if overlaps and not hit["exact"]:
            continue
        units = [u for u in units if u not in overlaps]
        category = hit["category"]
        # Do not infer a new speaker, provenance or a specific selling point.
        profile = dict(role=hit["role"], speech=hit["speech"], scene=None, groups=[], uses=[],
                       features=[], requires=[], terms=[], spans=[], copies=[])
        children = [dict(shot=n, start_frame=bounds[n-1], end_frame=bounds[n], name=name, profile=profile)
                    for n, name in enumerate(hit["names"], a)]
        words = [word for name in hit["names"] for word in name.split("_")]
        title = "_".join(w for i, w in enumerate(words) if not i or w != words[i-1])
        unit = dict(first_shot=a, last_shot=b, start_frame=bounds[a-1], end_frame=bounds[b],
                    name=title, category=[category], children=children if b > a else [], profile=profile)
        add_library_names(unit)
        units.append(unit)
    return sorted(units, key=lambda u: u["first_shot"])
