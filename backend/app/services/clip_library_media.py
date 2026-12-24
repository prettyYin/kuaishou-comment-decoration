"""Frame-accurate library I/O. Only validated, published files can supply pixels."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from sqlalchemy import select

from app.models import ClipAsset, ClipLibraryMedia, ClipSource
from app.services import clip_engine as engine
from app.services.clip_lab_storage import media_path

_render_slots = BoundedSemaphore(3)


@lru_cache(maxsize=16)
def _published_index(path, file_stamp):
    # Neighbouring children often share a long original. A changed file invalidates the index.
    return engine._index(path)


@dataclass(frozen=True)
class Piece:
    key: str
    start: int
    end: int
    stamp: str
    job_id: int | None
    # Only set for checked, shot-level library publications, never for whole-source trials.
    edition: str | None = None


def stamp(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}"


def clock(info):
    tb = Fraction(*info["time_base"])
    return [float((p - info["frame_pts"][0]) * tb * 1000)
            for p in [*info["frame_pts"], info["end_pts"]]]


def verify(path, expected, sound, *, copied_seconds=None):
    info = engine._index(path)
    if info["frame_count"] != len(expected) - 1:
        raise ValueError("帧数与原片区间不符")
    if any(abs(t - (ref - expected[0])) > 3 for t, ref in zip(clock(info), expected)):
        raise ValueError("帧时间与原片区间不符")
    if info["has_audio"] != sound:
        raise ValueError("音轨与原片不符")
    if sound:
        audio = next(s for s in engine._streams(path) if s["codec_type"] == "audio")
        tb = Fraction(audio["time_base"])
        duration = copied_seconds if copied_seconds is not None else (expected[-1] - expected[0]) / 1000
        if (abs(audio.get("start_pts", 0) * tb) > .025
                or abs(audio.get("duration_ts", 0) * tb - duration) > .025):
            raise ValueError("音轨时长或起点不符")
    return info


def checked_piece(key, start, end, job_id, times, sound, known):
    path = media_path(key)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("文件缺失")
    current = stamp(path)
    if known.get(key) != (start, end, current):
        verify(path, times[start:end + 1], sound)
        if current != stamp(path):
            raise ValueError("读取时文件已变更")
    return Piece(key, start, end, current, job_id)


def clean_root(job, source, revision):
    root = job.result.get("root") if isinstance(job.result, dict) else None
    parent = f"Clean/{source.id}/v{revision.version}"
    if (not isinstance(root, str) or not root.startswith(parent + "/")
            or any(part in {"", ".", ".."} for part in root.split("/")) or "\\" in root
            or media_path(root).parent != media_path(parent)):
        raise ValueError("成品目录与来源或版本不符")
    return root


SHOT_JOB = "library_clean"


def shot_edition(job, source, revision, bounds):
    """A local publication is tied to the exact source, revision and physical cut."""
    record = job.result
    if (job.kind != SHOT_JOB or job.status != "ready" or job.source_id != source.id
            or revision.source_id != source.id or job.revision_id != revision.id
            or not isinstance(record, dict) or record.get("schema") != 1
            or record.get("source_hash") != source.content_sha256 or record.get("checked") is not True
            or record.get("edition") not in ("silent", "keep_audio")):
        raise ValueError("原料清洗记录与当前来源不符")
    shot = record.get("shot")
    if (type(shot) is not int or not 1 <= shot < len(bounds)
            or [record.get("start"), record.get("end")] != bounds[shot-1:shot+1]):
        raise ValueError("清洗单镜区间与切点不符")
    return record["edition"]


def shot_file(job, source, revision, bounds, times, known):
    edition = shot_edition(job, source, revision, bounds)
    root = clean_root(job, source, revision)
    key = f"{root}/clean.mp4"
    if media_path(key) != media_path(root) / "clean.mp4":
        raise ValueError("清洗文件路径无效")
    record = job.result
    sound = edition == "keep_audio" and source.stream_info["has_audio"]
    piece = checked_piece(key, record["start"], record["end"], job.id, times, sound, known)
    if piece.stamp != record.get("stamp"):
        raise ValueError("清洗文件已更改")
    return Piece(piece.key, piece.start, piece.end, piece.stamp, job.id, edition)


def clean_files(job, source, revision, bounds, times, protected, known, errors):
    """Reject the whole manifest on inconsistent mapping, isolate individual broken files."""
    from app.services.clip_volcengine import ENGINE

    data = job.result
    if (not isinstance(data, dict) or "shot" not in data or data.get("engine") != ENGINE
            or type(data.get("count")) is not int or not isinstance(data.get("root"), str)):
        raise ValueError("缺少有效的去字幕成品记录")
    shot = data["shot"]
    root = clean_root(job, source, revision)
    sound = source.stream_info["has_audio"]

    def get(relative, a, b):
        key = f"{root}/{relative}"
        if media_path(key) != media_path(root) / relative:
            raise ValueError("分镜文件路径无效")
        return checked_piece(key, a, b, job.id, times, sound, known)

    def overlaps(a, b):
        return any(a < stop and b > first for first, stop in protected)

    if shot is not None:
        if type(shot) is not int or not 1 <= shot < len(bounds) or data["count"] != 1:
            raise ValueError("单镜范围无效")
        a, b = bounds[shot - 1:shot + 1]
        if not overlaps(a, b):
            yield get("clean.mp4", a, b)
        return

    manifest = media_path(f"{root}/manifest.json")
    if manifest != media_path(root) / "manifest.json" or not manifest.is_file():
        raise ValueError("整片清单缺失")
    meta = json.loads(manifest.read_bytes())
    kept = data.get("protected", [])
    if (not isinstance(meta, dict) or meta.get("source_id") != source.id
            or meta.get("version") != revision.version or meta.get("engine") != ENGINE
            or meta.get("frame_origin") != 0 or meta.get("range_convention") != "[start_frame, end_frame)"
            or meta.get("has_audio") is not sound or meta.get("cuts") != revision.cuts
            or meta.get("protected", []) != kept or not isinstance(meta.get("segments"), list)
            or len(meta["segments"]) != len(bounds) - 1 or data["count"] != len(bounds) - 1
            or not isinstance(kept, list) or any(not isinstance(pair, list) or len(pair) != 2
                or any(type(n) is not int or n not in bounds for n in pair)
                or pair[0] >= pair[1] for pair in kept)):
        raise ValueError("整片清单与成片或切点版本不符")
    todo = []
    for n, seg in enumerate(meta["segments"], 1):
        a, b = bounds[n - 1:n + 1]
        skip = any(x <= a and b <= y for x, y in kept)
        if (not isinstance(seg, dict) or seg.get("index") != n
                or (seg.get("start_frame"), seg.get("end_frame")) != (a, b)
                or seg.get("file") != f"clip_{n:08d}.mp4" or seg.get("excluded") is not False
                or seg.get("keep_original", False) is not skip
                or any(type(seg.get(field)) not in (int, float) or abs(seg[field] - times[f]) > 1
                       for field, f in (("start_ms", a), ("end_ms", b)))):
            raise ValueError(f"清单第 {n} 镜区间或文件名异常")
        if not skip and not overlaps(a, b):
            todo.append((n, a, b, seg["file"]))
    # A whole movie alone does not establish that a missing shot was successfully published.
    get("clean.mp4", 0, bounds[-1])
    for n, a, b, filename in todo:
        try:
            yield get(f"clips/{filename}", a, b)
        except (ValueError, OSError, engine.ClipEngineError):
            errors.append(f"任务 {job.id} 第 {n} 镜文件缺失或音画校验失败")


def _combine(inputs, target, sound, preview):
    """Trim against each local clock. Do not concatenate AAC packets with encoder priming."""
    args, filters, pins = [], [], []
    for n, (path, a, b) in enumerate(inputs):
        info = _published_index(path, stamp(path))
        pts = info["frame_pts"] + [info["end_pts"]]
        args.extend([*engine._INPUT_OPTIONS, "-i", str(path)])
        filters.append(f"[{n}:{info['video_stream']}]trim=start_frame={a}:end_frame={b},"
                       f"setpts=PTS-STARTPTS,setsar=1,format=yuv420p[v{n}]")
        pins.append(f"[v{n}]")
        if sound:
            filters.append(f"[{n}:{info['audio_stream']}]{engine._audio_filter(info, pts[a], pts[b])},"
                           f"aformat=channel_layouts=stereo[a{n}]")
            pins.append(f"[a{n}]")
    filters.append("".join(pins) + f"concat=n={len(inputs)}:v=1:a={int(sound)}[v]" + ("[a]" if sound else ""))
    if preview:
        filters.append("[v]scale=540:540:force_original_aspect_ratio=decrease:force_divisible_by=2[out]")
    audio = ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"] if sound else ["-an"]
    engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-copyts", *args,
                 "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
                 "-map", "[out]" if preview else "[v]", *audio, "-map_metadata", "-1",
                 "-fps_mode", "passthrough", "-enc_time_base:v", "1/90000", "-c:v", "libx264",
                 "-threads:v", "3", "-preset", "veryfast", "-crf", "23" if preview else "17",
                 "-bf", "0", "-movflags", "+faststart", str(target)])


def render(db, asset: ClipAsset, source: ClipSource, mode: str) -> Path:
    """Resolve only the chosen asset. Cache paths never contain user-controlled names."""
    files = {m.id: m for m in db.scalars(select(ClipLibraryMedia).where(
        ClipLibraryMedia.source_id == source.id,
        ClipLibraryMedia.id.in_({s[0] for s in asset.slices})))}
    inputs, identity = [], []
    for mid, a, b in asset.slices:
        m = files.get(mid)
        if not m or not m.start_frame <= a < b <= m.end_frame:
            raise ValueError("素材区间异常")
        path = media_path(m.storage_key)
        if stamp(path) != m.stamp:
            raise ValueError("原料文件已更改")
        inputs.append((path, a - m.start_frame, b - m.start_frame))
        identity.append((mid, m.stamp, a, b))
    if not inputs:
        raise ValueError("暂无可用文件")
    if mode == "export" and len(inputs) == 1:
        mid, a, b = asset.slices[0]
        if (a, b) == (files[mid].start_frame, files[mid].end_frame):
            return inputs[0][0]
    version = 2 if mode == "cover" else 1
    token = hashlib.sha256(json.dumps([version, asset.revision_id, identity]).encode()).hexdigest()[:24]
    ext = "jpg" if mode == "cover" else "mp4"
    dest = media_path(f"Cache/library/{asset.id}/{token}-{mode}.{ext}")
    slices, work = asset.slices, source.work_key
    db.commit()
    if dest.is_file() and dest.stat().st_size:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _render_slots, TemporaryDirectory(dir=dest.parent) as tmp:
        if dest.is_file() and dest.stat().st_size:
            return dest
        output = Path(tmp) / dest.name
        info = engine._load_index(media_path(work))
        times = clock(info)
        if mode == "cover":
            path, start, _ = inputs[0]
            # Match the preview's first decoded frame, even for VFR and nonzero slice offsets.
            engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", *engine._INPUT_OPTIONS,
                         "-i", str(path), "-an", "-vf", f"trim=start_frame={start},setpts=PTS-STARTPTS,"
                         "scale=360:360:force_original_aspect_ratio=decrease", "-frames:v", "1", str(output)])
        else:
            expected = [0.]
            for _, start, end in slices:
                offset = expected[-1] - times[start]
                expected.extend(t + offset for t in times[start + 1:end + 1])
            # A library shot can be silent even when the source and the parent KOL have audio.
            tracks = {_published_index(path, stamp(path))["has_audio"] for path, _, _ in inputs}
            if len(tracks) != 1:
                raise ValueError("组合不能混用原声和无声文件")
            sound = tracks.pop()
            if len(inputs) == 1:
                path, start, end = inputs[0]
                engine._encode(path, _published_index(path, identity[0][1]), start, end, output,
                               preview=mode == "preview")
            else:
                _combine(inputs, output, sound, mode == "preview")
            verify(output, expected, sound)
        if not output.is_file() or not output.stat().st_size:
            raise ValueError("生成素材失败")
        if not dest.exists():
            output.replace(dest)
    return dest
