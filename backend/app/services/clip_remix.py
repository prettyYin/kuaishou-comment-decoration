"""Plan the entire target archive. Candidate IDs never stand in for timeline positions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cached_property

from sqlalchemy import select

from app.models import Brand, BrandSpu, ClipAsset, ClipJob, ClipLibraryMedia, ClipRevision, ClipSource
from app.schemas.clip_lab import ClipPortraitUnit
from app.schemas.clip_remix import Position, RemixPlan, Replacement
from app.services import clip_actions, clip_candidates as match, clip_engine, clip_library
from app.services import clip_library_media as media, clip_originals, clip_portraits
from app.services.clip_lab_storage import media_path

STALE = "原片、文稿或候选素材已变化，请重新匹配"
SUBTITLES = "候选带原字幕，无法确认文字、角标与原声一致"
UNAVAILABLE = "候选文件缺失、过期或区间不完整"
DURATION = "没有时长在原位 0.8～1.2 倍内的完整动作"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Movie:
    source: ClipSource
    revision: ClipRevision
    ranges: list
    lines: list
    archive_stamp: str

    @cached_property
    def times(self):
        info = clip_engine._load_index(media_path(self.source.work_key))
        times = media.clock(info)
        bounds = [0, *self.revision.cuts, self.source.stream_info["frame_count"]]
        if (len(times) != bounds[-1] + 1 or info["has_audio"] != self.source.stream_info["has_audio"]
                or any(a >= b for a, b in zip(bounds, bounds[1:]))
                or any(a >= b for a, b in zip(times, times[1:]))):
            raise ValueError(STALE)
        return times

    def speech(self, start, end, *, display=False):
        # Same per-shot tolerance and ordered cue union as shotScript.indexScript.
        bounds = [self.times[n] for n in [start, *(c for c in self.revision.cuts if start < c < end), end]]
        return self.speech_between(bounds, display=display)

    def speech_between(self, bounds, *, display=True):
        words = []
        for line in self.lines:
            if line.get("origin") == "screen" or line.get("is_speech") is False:
                continue
            a, b = line["start_ms"], line["end_ms"]
            if a < b and any(min(y, b) - max(x, a) >= min(160, (b-a)/5, (y-x)/5)
                             for x, y in zip(bounds, bounds[1:])):
                words.append(line["edit"] if line.get("edit") is not None else line["text"])
        if display:
            return "".join(("，" if i and not words[i-1].endswith(tuple("，。！？、…,.!?~～")) else "") + text
                           for i, text in enumerate(words))
        return " ".join(words)

    @cached_property
    def identity(self):
        s = self.source
        return digest([s.id, s.brand_id, s.spu_id, s.version, s.original_name, s.content_sha256,
                       s.storage_key, self.archive_stamp, s.work_key,
                       media.stamp(media_path(s.work_key) / "index.json"), self.revision.id, self.revision.cuts,
                       [r.model_dump() for r in self.ranges], self.lines])


def movie(db, source):
    rev = db.scalar(select(ClipRevision).filter_by(source_id=source.id, version=source.version))
    if not rev or not source.stream_info or not source.work_key or source.deleted_at:
        raise ValueError(STALE)
    script = db.scalar(select(ClipJob).filter_by(source_id=source.id, kind="script")
                       .order_by(ClipJob.id.desc()).limit(1))
    lines = script.result.get("lines", []) if script and script.status == "ready" and script.result else []
    return Movie(source, rev, clip_originals.ranges(db, source, rev), lines,
                 media.stamp(media_path(source.storage_key)))


def timeline(main):
    """Fold only complete actions. Preserve KOL inserts, out-of-library shots and both ends."""
    entries = clip_library.entries(main.source, main.revision, main.ranges, {}, [], {}, [], timeline=True)
    direct = {e.first: e for r in entries if r.kind == "kol" for e in r.children}
    starts = {}
    for e in entries:
        if e.kind == "kol" or e.first in direct:
            continue
        # Do not occupy a whole review shot with a partial combo (e.g. lip makeup).
        if e.children and e.end != e.children[-1].end:
            continue
        if e.kind in clip_library.WHOLE_NAMES or e.first not in starts or starts[e.first].last < e.last:
            starts[e.first] = e
    starts.update(direct)
    rows, n, frame = [], 1, 0
    while n <= len(main.revision.cuts) + 1:
        entry = starts.get(n)
        if not entry or entry.start != frame or entry.end <= frame:
            raise ValueError("原片分组未连续覆盖切点，请核对标注")
        rows.append(entry)
        n, frame = entry.last + 1, entry.end
    if frame != len(main.times) - 1:
        raise ValueError("原片时间线不完整")
    return rows


def _portrait(a, source):
    return ClipPortraitUnit(
        source_id=source.id, brand_id=source.brand_id, spu_id=source.spu_id, version=source.version,
        name=a.name, subtype=a.subtype, family_key=a.family_key, origin_key=a.origin_key,
        origin_candidates=a.origin_candidates or [], duration_ms=a.duration_ms,
        first_shot=a.first_shot, last_shot=a.last_shot, start_frame=a.start_frame, end_frame=a.end_frame)


def _conflict(left, right):
    a, b = left.asset, right.asset
    return match.overlap(left, right) or bool(a.family_key and b.family_key and (
        a.family_key == b.family_key or a.origin_key == b.origin_key))


def _asset_identity(a):
    if a.kind in clip_library.WHOLE_NAMES:
        return digest([a.source_id, a.revision_id, a.kind, a.person, a.start_frame, a.end_frame, a.slices])
    return digest([a.source_id, a.spu_id, a.revision_id, a.original, a.kind, a.name, a.display_name,
                   a.first_shot, a.last_shot, a.start_frame, a.end_frame, a.profile, a.slices,
                   a.family_key, a.origin_key, a.origin_candidates, a.subtype])


class Inputs:
    """Scope all reads to the already authorised source product, including worker rechecks."""
    def __init__(self, db, source, asset_ids=None):
        if source.destination == "material":
            raise ValueError("请从原片库选择对标视频")
        self.db = db
        self.main = movie(db, source)
        self.movies = {source.id: self.main}
        stmt = (select(ClipAsset, ClipSource).join(ClipSource, ClipSource.id == ClipAsset.source_id)
                .join(ClipRevision, ClipRevision.id == ClipAsset.revision_id)
                .where(ClipAsset.spu_id == source.spu_id, ClipSource.spu_id == source.spu_id,
                       ClipSource.brand_id == source.brand_id, ClipSource.deleted_at.is_(None),
                       ClipSource.destination != "benchmark",
                       (ClipSource.id == source.id) | (ClipSource.content_sha256 != source.content_sha256),
                       ClipRevision.source_id == ClipSource.id, ClipRevision.version == ClipSource.version,
                       ClipAsset.active.is_(True), ClipAsset.deleted_at.is_(None),
                       ClipAsset.kind.in_(("shot", "demo", "part", *clip_library.WHOLE_NAMES))))
        if asset_ids is not None:
            stmt = stmt.where(ClipAsset.id.in_(asset_ids))
        rows = db.execute(stmt.order_by(ClipAsset.id)).all()
        self.assets = {a.id: a for a, _ in rows}
        self.sources = {s.id: s for _, s in rows}
        mids = {mid for a in self.assets.values() for mid, _, _ in a.slices}
        self.files = {m.id: m for m in db.scalars(select(ClipLibraryMedia).where(
            ClipLibraryMedia.id.in_(mids), ClipLibraryMedia.source_id.in_(self.sources)))}
        self.resolved = {}

    def donor(self, view):
        sid = view.asset.source_id
        if sid not in self.movies:
            self.movies[sid] = movie(self.db, self.sources[sid])
        return self.movies[sid]

    def resolve(self, view):
        """Bind a complete view to published local file intervals, without exposing their keys."""
        key = (view.asset.id, view.segment)
        if key in self.resolved:
            return self.resolved[key]
        donor, a = self.donor(view), view.asset
        pos, pieces = view.start, []
        if not 0 <= pos < view.end < len(donor.times):
            raise ValueError(UNAVAILABLE)
        for mid, x, y in view.media().slices:
            file = self.files.get(mid)
            if (not file or file.source_id != a.source_id or x != pos
                    or not file.start_frame <= x < y <= file.end_frame or y > view.end):
                raise ValueError(UNAVAILABLE)
            path = media_path(file.storage_key)
            if media.stamp(path) != file.stamp:
                raise ValueError(UNAVAILABLE)
            if a.original:
                whole = a.kind in clip_library.WHOLE_NAMES
                if file.job_id or not any(
                        (r.kind == a.kind if whole else r.kind == "kol")
                        and (not whole or (x, y) == (a.start_frame, a.end_frame) == (r.start_frame, r.end_frame))
                        and (r.start_frame, r.end_frame) == (file.start_frame, file.end_frame)
                        and clip_originals.asset_path(donor.source, r) == path for r in donor.ranges):
                    raise ValueError(UNAVAILABLE)
            else:
                job = self.db.get(ClipJob, file.job_id) if file.job_id else None
                bounds = [0, *donor.revision.cuts, len(donor.times)-1]
                if job and job.kind == media.SHOT_JOB:
                    edition = media.shot_edition(job, donor.source, donor.revision, bounds)
                    if (edition != "silent" or job.result["start"] != file.start_frame
                            or job.result.get("stamp") != file.stamp
                            or any(r.kind != "kol" and r.start_frame < y and x < r.end_frame
                                   for r in donor.ranges)):
                        raise ValueError(UNAVAILABLE)
                elif (not job or job.kind != "mediakit" or job.status != "ready" or job.source_id != a.source_id
                      or job.revision_id != a.revision_id or any(
                          r.start_frame < y and x < r.end_frame for r in donor.ranges)):
                    raise ValueError(UNAVAILABLE)
                root = media.clean_root(job, donor.source, donor.revision)
                shot = bounds.index(file.start_frame) + 1
                single = job.result.get("shot")
                expected = "clean.mp4" if single == shot else f"clips/clip_{shot:08d}.mp4"
                if (single not in (None, shot) or file.end_frame != bounds[shot]
                        or path != media_path(root) / expected):
                    raise ValueError(UNAVAILABLE)
            pieces.append(dict(key=file.storage_key, stamp=file.stamp, media_id=mid, job_id=file.job_id,
                               base=file.start_frame, start=x, end=y,
                               offset_ms=donor.times[x] - donor.times[view.start]))
            pos = y
        if pos != view.end:
            raise ValueError(UNAVAILABLE)
        self.resolved[key] = pieces
        return pieces

    def freeze(self, plan):
        used = {self.main.source.id}
        clips = []
        for row in plan.positions:
            item = row.replacement
            if not item:
                continue
            asset = self.assets.get(item.asset_id)
            if not asset or (asset.original and not (plan.trial or item.whole)):
                raise ValueError(STALE)
            if item.whole or asset.kind in clip_library.WHOLE_NAMES:
                if (not asset.original or asset.kind != item.whole or item.edits or item.segment is not None
                        or item.speed != 1 or not any(r.kind == item.whole and
                        (r.start_frame, r.end_frame) == (row.start_frame, row.end_frame) for r in self.main.ranges)):
                    raise ValueError(STALE)
            view = match.View(asset, item.segment)
            if (asset.source_id, view.start, view.end) != (item.source_id, item.start_frame, item.end_frame):
                raise ValueError(STALE)
            used.add(asset.source_id)
            clips.append(dict(at=row.start_frame, asset=_asset_identity(asset), files=self.resolve(view)))
            if item.edits:
                from app.services.clip_subshots import assemble
                if any(edit.original and not plan.trial for edit in item.edits.values()):
                    raise ValueError(STALE)
                assemble(self, clips[-1], item)
                used.update(edit.source_id for edit in item.edits.values())
        examples = clip_actions.examples_path(self.main.source.brand_id, self.main.source.spu_id)
        return dict(movies={str(sid): self.movies[sid].identity for sid in used}, clips=clips,
                    catalog=media.stamp(examples) if examples.is_file() else None)


def _target(main, e):
    data = e.data
    # Transient object only. Matching shares View's exact interval and copy rules with the library.
    return ClipAsset(source_id=main.source.id, spu_id=main.source.spu_id, first_shot=e.first, last_shot=e.last,
                     start_frame=e.start, end_frame=e.end, kind=e.kind, profile=data.get("profile"),
                     duration_ms=round(main.times[e.end] - main.times[e.start]), name=data["name"],
                     family_key=data.get("family_key"), origin_key=data.get("origin_key"),
                     origin_candidates=data.get("origin_candidates"), subtype=(data["category"] + [None])[1])


def _eligible(inputs, target, options, trial):
    if not options.choices:
        return options
    times = inputs.main.times
    duration = times[target.end_frame] - times[target.start_frame]
    ranked, rejected = [], {}
    for v in options.choices:
        try:
            clock = inputs.donor(v).times
            length = clock[v.end] - clock[v.start]
            if not 0.8 - 1e-9 <= length / duration <= 1.2 + 1e-9:
                rejected[DURATION] = None
                continue
            inputs.resolve(v)
            if v.asset.original and not trial:
                rejected[SUBTITLES] = None
                continue
            ranked.append((round(abs(length - duration), 6), v))
        except (OSError, TypeError, ValueError, KeyError, IndexError, clip_engine.ClipEngineError):
            rejected[UNAVAILABLE] = None
    if ranked:
        return match.Matches([v for _, v in sorted(ranked, key=lambda pair: pair[0])])
    return match.Matches([], "；".join(k for k in rejected if k != DURATION) or DURATION)


def _options(inputs, targets, trial):
    source = inputs.main.source
    pool = match.Pool(inputs.assets.values())
    # Reserve confirmed repeats even when the retained footage has no library file yet.
    pool.copies.setdefault(source.id, []).extend(c for a in targets for c in match.View(a).copies())
    retained = [_portrait(a, source) for a in targets if a.family_key]
    portraits = {(a.source_id, a.start_frame, a.end_frame): a for a in inputs.assets.values() if a.family_key}
    library = [_portrait(a, inputs.sources[a.source_id]) for a in portraits.values()]
    for a in targets:
        if a.kind in clip_library.WHOLE_NAMES:
            yield match.Matches([], f"{clip_library.WHOLE_NAMES[a.kind]}保留完整音画，可在整段素材中替换")
        elif a.kind == "fragment":
            yield match.Matches([], "短残片随原片保留")
        elif a.family_key:
            unit = _portrait(a, source)
            related = clip_portraits.choices(unit, library, used=[u for u in retained if u != unit])
            views = [match.View(portraits[u.source_id, u.start_frame, u.end_frame])
                     for option in related.alternatives for u in [option.preferred, *option.other_edits]
                     if u.subtype == unit.subtype]
            yield _eligible(inputs, a, match.Matches(views, "暂无已确认不同源且片内未用的同类妆造"), trial)
        else:
            options = pool.find(match.View(a), local=bool((a.profile or {}).get("scene")), duration=1)
            yield _eligible(inputs, a, options, trial)


def position(inputs, a, v, reason):
    main = inputs.main
    start, end = a.start_frame, a.end_frame
    row = Position(first_shot=a.first_shot, last_shot=a.last_shot, start_frame=start, end_frame=end,
                   start_ms=main.times[start], end_ms=main.times[end], name=a.name,
                   speech=main.speech(start, end), requires=sorted(match.View(a).field("requires")),
                   reason=reason or ("已确认不同源的同类妆造" if a.family_key else "用途、动作与口播要求匹配"))
    if v:
        donor, b = inputs.donor(v), v.asset
        duration = donor.times[v.end] - donor.times[v.start]
        whole = b.kind if b.kind in clip_library.WHOLE_NAMES else None
        row.replacement = Replacement(
            whole=whole,
            asset_id=b.id, source_id=b.source_id, version=donor.revision.version,
            original_name=donor.source.original_name, name=v.span["name"] if v.span else b.display_name,
            original=b.original, segment=v.segment, first_shot=b.first_shot, last_shot=b.last_shot,
            start_frame=v.start, end_frame=v.end, duration_ms=duration,
            speed=1 if whole else round(duration / (row.end_ms-row.start_ms), 8), speech=donor.speech(v.start, v.end))
    return row


def build(inputs, trial, *, keep_opening=True):
    main = inputs.main
    targets = [_target(main, e) for e in timeline(main)]
    options = list(_options(inputs, targets, trial))
    if keep_opening:
        stop = next((r.end_frame for r in main.ranges if r.kind == "kol" and r.start_frame == 0),
                    targets[0].end_frame)
        for i, target in enumerate(targets):
            if target.start_frame < stop:
                options[i] = match.Matches([], "已固定原画面")
    choices = match.allocate(options, _conflict)
    rows = []
    for a, (v, reason) in zip(targets, choices):
        rows.append(position(inputs, a, v, reason))
    plan = RemixPlan(source_id=main.source.id, original_name=main.source.original_name,
                     version=main.source.version, has_audio=main.source.stream_info["has_audio"],
                     trial=trial, positions=rows, replaced=0, status="unchanged", token="")
    summarize(plan)
    plan.token = digest([plan.model_dump(), inputs.freeze(plan)])
    return plan


def summarize(plan):
    plan.replaced = sum(bool(row.replacement) for row in plan.positions)
    plan.status = ("ready" if plan.replaced == len(plan.positions) else "partial") if plan.replaced else "unchanged"


def validate(db, job, *, for_iteration=False):
    plan = RemixPlan.model_validate(job.result["plan"])
    source = db.scalar(select(ClipSource).join(Brand, Brand.id == ClipSource.brand_id)
                       .join(BrandSpu, BrandSpu.id == ClipSource.spu_id)
                       .where(ClipSource.id == job.source_id, ClipSource.deleted_at.is_(None),
                              BrandSpu.brand_id == Brand.id, Brand.is_active.is_(True), BrandSpu.is_active.is_(True)))
    if not source or plan.source_id != source.id or plan.version != source.version:
        raise ValueError(STALE)
    ids = {r.replacement.asset_id for r in plan.positions if r.replacement}
    ids.update(edit.asset_id for r in plan.positions if r.replacement for edit in r.replacement.edits.values())
    inputs = Inputs(db, source, ids)
    frozen = inputs.freeze(plan)
    if job.result.get("studio"):
        frozen.pop("catalog")
        if for_iteration and plan.trial and job.status == "ready":
            # Old trials may have used a KOL child before its silent edition
            # was linked. Only reuse the selection hint for the same frames.
            # A pin, export worker or retry must still match the sealed files.
            prior = {clip["at"]: clip for clip in job.result["inputs"]["clips"]}
            rows = {row.start_frame: row.replacement for row in plan.positions}
            for i, clip in enumerate(frozen["clips"]):
                item = rows[clip["at"]]
                asset = inputs.assets[item.asset_id]
                if (item.original and not asset.original and asset.kind == "shot"
                        and not item.edits and not item.whole and item.segment is None
                        and clip["at"] in prior):
                    frozen["clips"][i] = prior[clip["at"]]
    if inputs.main.revision.id != job.revision_id or frozen != job.result["inputs"]:
        raise ValueError(STALE)
    return inputs, plan
