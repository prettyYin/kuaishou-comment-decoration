"""Product-specific, developer-approved actions, reuse intervals and editorial groupings."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services import clip_actions as actions
from app.services.clip_action_names import add_library_names
from app.services.clip_actions import Word
from app.services.clip_engine import RESIDUAL_FRAMES
from app.services.clip_lab_storage import media_path
from app.services.clip_sections import WHOLE_NAMES


class Interval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Copy(Interval):
    token: Word
    offset: int = Field(default=0, ge=0)


class Motion(Interval):
    name: Word
    uses: list[Word] = Field(default_factory=list)
    features: list[Word] = Field(default_factory=list)


class CatalogLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int = Field(gt=0)
    version: int = Field(gt=0)
    first_shot: int = Field(gt=0)
    last_shot: int = Field(gt=0)
    kind: Literal["shot", "demo", "part"]
    name: str = Field(min_length=1, max_length=160)
    category: Word
    subtype: Word | None = None
    groups: list[Word] = Field(default_factory=list)
    uses: list[Word] = Field(default_factory=list)
    features: list[Word] = Field(default_factory=list)
    requires: list[Word] = Field(default_factory=list)
    terms: list[Word] = Field(default_factory=list)
    role: Literal["positive", "pain", "contrast", "neutral"] = "neutral"
    speech: bool = False
    scene: Word | None = None
    spans: list[Motion] = Field(default_factory=list)
    copies: list[Copy] = Field(default_factory=list)
    transfer: bool = False
    end_frame: int | None = None

    def compile(self, digest, bounds, fingerprint):
        first, last = self.first_shot, self.last_shot
        if not first <= last < len(bounds) or (first == last) != (self.kind == "shot"):
            raise ValueError("素材类别与镜头区间不符")
        if {self.category, *self.groups} & {actions.PORTRAIT_CATEGORY, "未分类", *WHOLE_NAMES.values()}:
            raise ValueError("专用原料类别不能通过普通动作标注生成")
        cuts = bounds[first-1:last+1]
        stop = self.end_frame if self.end_frame is not None else cuts[-1]
        if (not cuts[-2] < stop <= cuts[-1] or (first == last and stop != cuts[-1])
                or stop - cuts[0] <= RESIDUAL_FRAMES):
            raise ValueError("动作组末帧越界")
        if self.spans and (first != last or self.spans[0].start != cuts[0] or self.spans[-1].end != stop
                           or any(l.end != r.start for l, r in zip(self.spans, self.spans[1:]))):
            raise ValueError("镜内动作须按顺序完整覆盖本镜")
        for part in [*self.spans, *self.copies]:
            if not cuts[0] <= part.start < part.end <= stop:
                raise ValueError("素材子区间越界")
        if self.transfer and (first != last or self.speech or self.spans or self.role == "pain"):
            raise ValueError("仅允许迁移独立、无口型、无分段的已核准画面标签")
        profile = self.model_dump(exclude={"source_id", "version", "first_shot", "last_shot",
                                          "kind", "transfer", "end_frame"})
        return dict(content_sha256=digest, bounds=cuts, kind=self.kind, end=stop, profile=profile,
                    signature=fingerprint(first) if self.transfer else None)


def _labels(source, bounds, shots):
    path = actions.examples_path(source.brand_id, source.spu_id)
    if not path.is_file():
        return []
    data = json.loads(path.read_bytes())
    if (data.get("brand_id"), data.get("spu_id")) != (source.brand_id, source.spu_id):
        return []
    indices = {f: i for i, f in enumerate(bounds)}
    labels, bank, explicit = [], [], set()
    for row in data.get("catalog", []):
        profile, cuts = row["profile"], row["bounds"]
        if row["signature"]:
            # Never infer a voice constraint, continuity or shared footage from appearance.
            transferable = dict(profile, requires=[], copies=[], scene=None, terms=[])
            bank.append((int(row["signature"], 16), transferable))
        i = indices.get(cuts[0])
        if (source.content_sha256 == row["content_sha256"] and i is not None
                and bounds[i:i+len(cuts)] == cuts):
            labels.append((i+1, i+len(cuts)-1, row["kind"], row["end"], profile))
            if row["kind"] == "shot":
                explicit.add(i+1)
    if bank and shots.keys() - explicit:
        for n, pair in actions.samples(media_path(source.work_key), bounds):
            if n in explicit or n not in shots or shots[n].data["name"] != "未分类":
                continue
            dist, _, match = actions._recognize(int(actions.signature(pair), 16), bank)
            if match and dist <= actions.ANCHOR_DISTANCE:
                labels.append((n, n, "shot", bounds[n], match))
    return sorted(labels, key=lambda x: x[1]-x[0])


def _apply(item, profile):
    data = item.data
    if data.get("family_key") or data["name"] not in ("未分类", profile["name"]):
        return
    old_category = data.get("category")
    data["name"] = profile["name"]
    data["category"] = [profile["category"]] + ([profile["subtype"]] if profile["subtype"] else [])
    if (item.kind == "shot" and profile["category"] == "使用演示"
            and old_category not in (None, ["未分类"], data["category"])):
        # Recompute a shortened title and its scoped terms when a selling point changed.
        data.setdefault("children", [])
        add_library_names(data)
    copies = list(profile["copies"])
    for child in item.children:
        for interval in child.data.get("profile", {}).get("copies", []):
            if interval["start"] < item.end:
                copies.append(dict(interval, end=min(item.end, interval["end"])))
    data["profile"] = dict(profile, copies=copies)
    terms = [*data.get("search_terms", []), *data["category"], *profile["terms"],
             *profile["groups"], *profile["features"], *profile["uses"]]
    for child in item.children:
        if child.end <= item.end:
            terms.extend(child.data.get("search_terms", []))
            terms.append(child.data["name"])
        else:
            terms.extend(name for name, start, _ in child.ordered_actions() if start < item.end)
    data["search_terms"] = list(dict.fromkeys(terms))


def _children(first, last, groups, shots):
    result = []
    n = first
    while n <= last:
        child = max((g for g in groups if g.first == n and g.last <= last
                     and g.last-g.first < last-first and g.end == shots[g.last].end),
                    key=lambda g: g.last, default=shots[n])
        result.append(child)
        n = child.last + 1
    return result


def clean_color_demo(entries):
    """Q58. Keep the labelled full explanation and separately expose its silent demo."""
    from app.services.clip_library import Entry

    for group in list(entries):
        profile = group.data.get("profile") or {}
        if (group.kind != "demo" or not group.original or not profile.get("speech")
                or profile.get("category") != "校色原理" or len(group.children) < 3
                or profile.get("name") != "三色并排_左右对比_试涂融合_指眼下"):
            continue
        *children, speaker = group.children
        if (not (speaker.data.get("profile") or {}).get("speech")
                or any(child.original or not child.slices for child in children)):
            continue
        slices = [s for child in children for s in child.slices]
        end = speaker.start
        if (slices[0][1] != group.start or slices[-1][2] != end
                or any(p.edition != "silent" for p, _, _ in slices)
                or any(left[2] != right[1] for left, right in zip(slices, slices[1:]))
                or any(e.kind in ("part", "demo") and (e.start, e.end) == (group.start, end)
                       for e in entries)):
            continue
        # Rebuild search terms and copy intervals from the retained children only.
        name = profile["name"].removesuffix("_指眼下")
        item = Entry("demo", group.first, children[-1].last, group.start, end,
                     {"name": name}, False, slices, children)
        _apply(item, dict(profile, name=name, speech=False, copies=[], spans=[],
                          features=[f for f in profile["features"] if f != "眼下"]))
        entries.append(item)


def apply_catalog(source, bounds, barriers, shots, entries, folded):
    from app.services.clip_library import Entry

    groups = [e for e in entries if e.children]
    for first, last, kind, end, profile in _labels(source, bounds, shots):
        members = [shots.get(n) for n in range(first, last+1)]
        if any(not m or m.kind != "shot" or m.data.get("family_key") for m in members):
            continue
        if (members[0].start != bounds[first-1] or members[-1].end != bounds[last]
                or any(l.end != r.start or l.original != r.original or r.start in barriers
                       for l, r in zip(members, members[1:]))):
            continue
        if first == last:
            _apply(members[0], profile)
            continue
        children = _children(first, last, groups, shots)
        if end < members[-1].end and not any(
            p["start"] == children[-1].start and p["end"] == end and p["uses"]
            and p["end"]-p["start"] > RESIDUAL_FRAMES
            for p in members[-1].data.get("profile", {}).get("spans", [])
        ):
            raise ValueError("组合截点须落在已确认的可用镜内动作边界")
        start = members[0].start
        group = next((g for g in groups if (g.kind, g.start, g.end) == (kind, start, end)), None)
        if group:
            if group.data["name"] != profile["name"]:
                continue
            group.children = children
        else:
            slices = []
            for child in children:
                for piece, a, b in child.slices:
                    if a >= end:
                        break
                    if slices and slices[-1][0] == piece and slices[-1][2] == a:
                        a = slices.pop()[1]
                    slices.append((piece, a, min(b, end)))
            group = Entry(kind, first, last, start, end, {"name": profile["name"]},
                          members[0].original, slices, children)
            entries.append(group)
            groups.append(group)
        _apply(group, profile)
        if end == bounds[last] and (first not in folded or folded[first].last < last):
            folded[first] = group
    # Existing groups may now include new, separately addressable selling points.
    entries.sort(key=lambda item: item.last-item.first)
