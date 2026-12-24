"""Original audiovisual segments. The immutable source and its exact bounds remain authoritative."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select

from app.models import ClipGroupLabel, ClipJob, ClipRevision, ClipSource
from app.schemas.clip_lab import ClipOriginal
from app.services.clip_engine import _INPUT_OPTIONS, _audio_filter, _encode, _load_index, _run, _streams, _tool
from app.services.clip_lab_storage import media_path
from app.services.clip_sections import recognized


def indices(source, revision):
    return {frame: i for i, frame in enumerate([0, *revision.cuts, source.stream_info["frame_count"]])}


def latest_group_job(db, source_id, *, ready=False):
    stmt = select(ClipJob).where(ClipJob.source_id == source_id, ClipJob.kind == "recommend")
    if ready:
        stmt = stmt.where(ClipJob.status == "ready")
    return db.scalar(stmt.order_by(ClipJob.id.desc()).limit(1))


def classify(db, source, revision, job):
    """Resolve labels and inferred groups against the same cut list used by the editor."""
    at = indices(source, revision)
    labels = {(r.start_frame, r.end_frame): r for r in db.scalars(
        select(ClipGroupLabel).where(ClipGroupLabel.source_id == source.id)
    )}
    takes = [ClipOriginal(kind="one_take", start_frame=a, end_frame=b,
                          first_shot=at[b], last_shot=at[b])
             for (a, b), label in sorted(labels.items())
             if label.category == "one_take" and a in at and b in at and at[b] == at[a] + 1]
    specials, excluded = [], set()
    for hit in recognized(source, revision):
        kind = hit["kind"]
        a, b = hit["start_frame"], hit["end_frame"]
        if kind == "exclude":
            excluded.add((a, b))
        elif kind != "action" and (a, b) not in labels and not any(
                a < span.end_frame and span.start_frame < b for span in takes):
            item = ClipOriginal.model_validate(hit)
            (takes if kind == "one_take" else specials).append(item)
    groups = []
    if job and job.status == "ready":
        for g in job.result["groups"]:
            a, b = g["start_frame"], g["end_frame"]
            if a not in at or b not in at or a >= b:
                continue
            label = labels.get((a, b))
            if (a, b) in excluded and not label:
                continue
            if (label and label.category == "one_take") or any(
                a < t.end_frame and t.start_frame < b for t in (*takes, *specials)
            ):
                continue
            groups.append((g, label, ClipOriginal(kind="kol", start_frame=a, end_frame=b,
                                                  first_shot=at[a] + 1, last_shot=at[b])))
    return takes, groups, specials


def ranges(db, source, revision):
    # A pending or failed re-analysis must not unprotect existing material.
    takes, groups, specials = classify(db, source, revision, latest_group_job(db, source.id, ready=True))
    keep = takes + specials + [item for _, label, item in groups if not label or label.category != "exclude"]
    return sorted(keep, key=lambda item: item.start_frame)


def asset_path(source, item: ClipOriginal) -> Path:
    # No user-supplied filenames. Re-numbering shots reuses the same media bytes.
    return media_path(f"OriginalSegments/{source.brand_id}/{source.spu_id}/{source.id}/"
                      f"{item.kind}_{item.start_frame}_{item.end_frame}.mp4")


def available(source, item):
    path = asset_path(source, item)
    return path.is_file() and path.stat().st_size > 0


def enqueue(db, source, revision):
    """Persist a whole-asset snapshot on each change, reusing existing files."""
    db.flush()
    items = ranges(db, source, revision)
    if not items:
        return
    segments = [item.model_dump() for item in items]
    previous = db.scalar(select(ClipJob).where(
        ClipJob.source_id == source.id, ClipJob.revision_id == revision.id,
        ClipJob.kind == "originals",
    ).order_by(ClipJob.id.desc()).limit(1))
    done = all(available(source, item) for item in items)
    if previous and previous.result["segments"] == segments and (
            previous.status in ("processing", "queued") or (previous.status == "ready" and done)):
        return
    db.add(ClipJob(source_id=source.id, revision_id=revision.id, kind="originals",
                   created_by=revision.created_by, status="ready" if done else "queued",
                   progress=100 if done else 0,
                   result={"segments": segments, "replace_scope": "whole", "keep_original": True}))


def backfill(db):
    for source, revision in db.execute(select(ClipSource, ClipRevision).join(ClipRevision, (
        (ClipRevision.source_id == ClipSource.id) & (ClipRevision.version == ClipSource.version)
    )).where(ClipSource.work_key.is_not(None), ClipSource.deleted_at.is_(None))):
        enqueue(db, source, revision)


def publish(source, revision, snapshot, progress):
    if source.deleted_at is not None or revision.source_id != source.id:
        raise ValueError("原片段的来源已不可用")
    info = _load_index(media_path(source.work_key))
    at = indices(source, revision)
    items = [ClipOriginal.model_validate(data) for data in snapshot["segments"]]
    for i, item in enumerate(items, 1):
        start, end = item.start_frame, item.end_frame
        if at.get(start) != item.first_shot - 1 or at.get(end) != item.last_shot or start >= end:
            raise ValueError("原片段与保存的切点不一致")
        if not available(source, item):
            dest = asset_path(source, item)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=dest.parent) as tmp:
                path = Path(tmp) / "segment.mp4"
                _encode(media_path(source.storage_key), info, start, end, path)
                if info["has_audio"] and not any(s["codec_type"] == "audio" for s in _streams(path)):
                    raise RuntimeError("原片段缺少原声音轨")
                path.replace(dest)
        progress(10 + 88 * i // len(items))
    return snapshot


def render_replacement(source, target, donor, candidate, dest):
    """Export a new movie directly from both archives without changing either source."""
    main = _load_index(media_path(source.work_key))
    other = _load_index(media_path(donor.work_key))
    pieces = [(0, main, 0, target.start_frame),
              (1, other, candidate.start_frame, candidate.end_frame),
              (0, main, target.end_frame, main["frame_count"])]
    pieces = [piece for piece in pieces if piece[2] < piece[3]]
    width, height = (main[k] + main[k] % 2 for k in ("width", "height"))
    sound = any(info["has_audio"] for _, info, _, _ in pieces)
    graph, pins = [], []
    for n, (i, info, a, b) in enumerate(pieces):
        first = info["frame_pts"][a]
        stop = info["frame_pts"][b] if b < info["frame_count"] else info["end_pts"]
        graph.append(
            f"[{i}:{info['video_stream']}]trim=start_pts={first}:end_pts={stop},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{n}]"
        )
        pins.append(f"[v{n}]")
        if sound:
            pin = f"[{i}:{info['audio_stream']}]" if info["has_audio"] else ""
            graph.append(f"{pin}{_audio_filter(info, first, stop)},aformat=channel_layouts=stereo[a{n}]")
            pins.append(f"[a{n}]")
    graph.append("".join(pins) + f"concat=n={len(pieces)}:v=1:a={int(sound)}[v]" + ("[a]" if sound else ""))
    audio = ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"] if sound else ["-an"]
    _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts", "-filter_complex_threads", "1",
          *_INPUT_OPTIONS, "-i", str(media_path(source.storage_key)),
          *_INPUT_OPTIONS, "-i", str(media_path(donor.storage_key)),
          "-filter_complex", ";".join(graph), "-map", "[v]", *audio, "-map_metadata", "-1",
          "-fps_mode", "passthrough", "-enc_time_base:v", "1/90000", "-c:v", "libx264",
          "-preset", "veryfast", "-threads:v", "3", "-crf", "17", "-bf", "0",
          "-movflags", "+faststart", str(dest)])
    streams = _streams(dest)
    count = next((s.get("nb_frames") for s in streams if s["codec_type"] == "video"), None)
    if (int(count or 0) != sum(b-a for _, _, a, b in pieces)
            or sound and not any(s["codec_type"] == "audio" for s in streams)):
        raise RuntimeError("替换成片的帧数或音轨不完整，请重试")
