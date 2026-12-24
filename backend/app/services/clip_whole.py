"""Whole-original alternatives for the studio, on the first archive's frame grid."""
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations
import re

import numpy as np

from app.services import clip_engine, clip_groups, clip_originals, clip_presenter
from app.services import clip_candidates as match, clip_remix as remix
from app.services.clip_lab_storage import media_path
from app.services.clip_combinations import Pick


@dataclass
class Segment:
    movie: object
    span: tuple
    kind: str
    asset: object = None
    group: dict = field(default_factory=dict)
    person: str | None = None
    faces: list = field(default_factory=list)
    identities: set = field(default_factory=set)
    duplicate: bool = False

    @property
    def key(self):
        return (self.movie.source.id, *self.span)


@lru_cache(maxsize=192)
def audible(path, stamp):
    samples = clip_engine._run([clip_engine._tool("ffmpeg"), "-v", "error", "-nostdin",
                                "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    pcm = np.frombuffer(samples, dtype="<i2").astype(float)
    return bool(pcm.size and np.sqrt(np.mean(pcm**2)) > 32)


def compatible(main, entry, candidate, files):
    movie = candidate.movie
    a, b = candidate.span
    src = movie.source.stream_info
    dst = main.source.stream_info
    if abs((src["width"]/src["height"])/(dst["width"]/dst["height"])-1) > .04:
        return False
    if candidate.kind != entry.kind:
        return False
    if candidate.kind != "one_take" or not entry.start:
        if not src["has_audio"] or not audible(media_path(files[0]["key"]), files[0]["stamp"]):
            return False
    say = movie.speech(a, b)
    if candidate.kind == "kol":
        if not say and candidate.group.get("speech_ratio", 0) < .15:
            return False
        if not entry.start and re.match("接下来|然后|其次|最后", say):
            return False
        if entry.end < len(main.times)-1 and re.search("最后总结|本期到这里|下期再见", say):
            return False
    elif candidate.kind == "one_take" and entry.start:
        lead = main.speech_between([max(0, main.times[entry.start]-2300), main.times[entry.start]])
        if any(scene in lead and scene not in say for scene in ("婚礼现场", "在车站", "在室内")):
            return False
    return True


def same_recording(a, b):
    # Retiming the entire recording changes absolute frame counts, but not
    # relative cut positions or the ordered midpoint signatures. Allow a
    # frame of rounding at each cut, never a match by rhythm alone.
    fields = {"lengths", "signature", "duration_ms"}
    if not (fields <= a.keys() and fields <= b.keys() and a["signature"] and b["signature"]):
        return False
    x, y = a["lengths"], b["lengths"]
    if len(x) < 4 or len(x) != len(y) or len(a["signature"]) != len(b["signature"]):
        return False
    if min(x) <= 0 or min(y) <= 0:
        return False
    if np.max(np.abs(np.cumsum(x)/sum(x) - np.cumsum(y)/sum(y))) > 1/sum(x) + 1/sum(y):
        return False
    normalized = dict(b, lengths=x, duration_ms=a["duration_ms"])
    return clip_groups.reused(a, normalized)


def collect(inputs, targets):
    """Deduplicate different publications of one recommendation. Faces only
    constrain co-occurrence, never merge separate recordings into one picture."""
    main = inputs.main
    group_maps = {}
    def segment(movie, kind, span, asset=None):
        seg = Segment(movie, span, kind, asset)
        if kind == "kol":
            sid = movie.source.id
            if sid not in group_maps:
                job = clip_originals.latest_group_job(inputs.db, sid, ready=True)
                group_maps[sid] = {(g["start_frame"], g["end_frame"]): g
                                   for g in (job.result["groups"] if job else [])}
            seg.group = group_maps[sid].get(span, {})
            seg.faces = clip_presenter.samples(movie, span)
            seg.person = asset.person if asset else None
            seg.identities.add("person/" + str(seg.key))
        return seg

    all_assets = list(inputs.assets.values())
    retained = {}
    candidates = []
    for entry in targets:
        span = entry.start, entry.end
        parent = next((a for a in all_assets if a.source_id == main.source.id and a.kind == entry.kind
                       and (a.start_frame, a.end_frame) == span), None)
        retained[entry.start] = segment(main, entry.kind, span, parent)
    for a in all_assets:
        if not a.original or a.kind not in remix.clip_library.WHOLE_NAMES or a.source_id == main.source.id:
            continue
        try:
            view = match.View(a)
            inputs.resolve(view)
            candidates.append(segment(inputs.donor(view), a.kind, (view.start, view.end), a))
        except (OSError, ValueError, KeyError, IndexError, clip_engine.ClipEngineError):
            continue
    for left, right in combinations([*retained.values(), *candidates], 2):
        if left.kind != "kol" or right.kind != "kol":
            continue
        reused = same_recording(left.group, right.group)
        if reused:
            right.duplicate = True
        named = left.person and right.person
        if (reused or named and left.person == right.person or clip_presenter.same(left.faces, right.faces)
                or not named and (not left.faces or not right.faces)):
            # A pair-specific conflict also covers an unknown retained presenter.
            key = f"person/{left.key}/{right.key}"
            left.identities.add(key)
            right.identities.add(key)
    return retained, candidates


def make_pick(studio, entry, candidate, pinned=False):
    from app.services.clip_studio import origins, repeated
    a = candidate.asset
    v = match.View(a)
    movie, main = candidate.movie, studio.main
    row = remix.position(studio.inputs, remix._target(main, entry), v, "整段替换，保留原声与字幕")
    # The parent owns the unmodified audio and picture. Its children still
    # carry evidence of overlap with the original, even after cleaning.
    copies = []
    for child in studio.inputs.assets.values():
        if (child.source_id == a.source_id and child.kind == "shot" and
                a.start_frame <= child.start_frame and child.end_frame <= a.end_frame):
            copies.extend((child.profile or {}).get("copies", []))
    proxy = remix.ClipAsset(source_id=a.source_id, start_frame=v.start, end_frame=v.end, profile={"copies": copies})
    whole = match.View(proxy)
    keys = set(origins(whole, movie)) | candidate.identities | {"whole/" + str(candidate.key)}
    length = round(row.replacement.duration_ms*studio.scale/1000)
    overlap = repeated(whole, movie, main, studio.copies, length)
    visual = remix.digest([entry.end, "whole", candidate.key])
    return Pick(row, visual, frozenset(keys), overlap, pinned, whole=True)


def integrate(studio):
    """Use a single decision for a whole insert or enter its local subplan."""
    entries = [e for e in studio.nodes.values() if e.kind in remix.clip_library.WHOLE_NAMES]
    if not entries:
        return
    retained, candidates = collect(studio.inputs, entries)
    for entry in sorted(entries, key=lambda e: e.start):
        i = next(n for n, g in enumerate(studio.groups) if g[0].row.start_frame == entry.start)
        group = studio.groups[i]
        target = retained[entry.start]
        if group[0].whole:
            # A locked whole is already the only branch.
            saved = next((c for c in candidates if c.asset.id == group[0].row.replacement.asset_id), None)
            if not saved:
                raise ValueError(remix.STALE)
            group[0] = make_pick(studio, entry, saved, True)
            group[0].whole = False
            continue
        for pick in group:
            pick.origins = pick.origins.union(target.identities)
        if any(lock["frames"][0] < entry.end and entry.start < lock["frames"][-1]
               for lock in studio.locks.values()):
            continue
        options = []
        for c in candidates:
            if c.kind != entry.kind or c.duplicate:
                continue
            try:
                files = studio.inputs.resolve(match.View(c.asset))
                if compatible(studio.main, entry, c, files):
                    options.append(make_pick(studio, entry, c))
            except (OSError, ValueError, clip_engine.ClipEngineError):
                continue
        length = studio.main.times[entry.end] - studio.main.times[entry.start]
        options.sort(key=lambda p: (p.repeat, abs(length-p.row.replacement.duration_ms),
                                    studio.inputs.assets[p.row.replacement.asset_id].usage_count))
        group[:0] = options
