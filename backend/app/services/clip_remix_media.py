"""Assemble disjoint video intervals on the target clock. Never map a donor audio stream."""
from __future__ import annotations

from bisect import bisect_left
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app import database
from app.models import ClipJob
from app.services import clip_engine as engine, clip_library_media as media, clip_remix
from app.services.clip_lab_storage import media_path


def _audio(path, info):
    if not info["has_audio"]:
        return ["-an"], None
    audio = next(s for s in engine._probe(path, "-show_entries",
                 "stream=index,codec_name,start_pts,duration_ts,time_base")["streams"]
                 if s["index"] == info["audio_stream"])
    # Preserve AAC packets (including encoder delay) when already aligned. Otherwise
    # decode the target track once, preserving any initial gap or trailing silence.
    duration = audio.get("duration_ts", 0) * Fraction(audio["time_base"])
    if (info["frame_pts"][0] == 0 and audio["codec_name"] == "aac" and audio.get("start_pts") == 0
            and abs(duration - info["end_pts"] * Fraction(*info["time_base"])) <= .05):
        return ["-map", f"0:{info['audio_stream']}", "-c:a", "copy"], duration
    return engine._audio_trim(info, info["frame_pts"][0], info["end_pts"]), None


def _clock_expr(times, start=0):
    if len(times) == 1:
        return str(round(times[0]*1000))
    mid = len(times)//2
    return (f"if(lt(N,{start+mid}),{_clock_expr(times[:mid], start)},"
            f"{_clock_expr(times[mid:], start+mid)})")


def render(source, plan, clips, output, preview, progress, *, main=None):
    info = engine._load_index(media_path(source.work_key))
    path = media_path(source.storage_key)
    clock = media.clock(info)
    w, h = (info[k] + info[k] % 2 for k in ("width", "height"))
    base = f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    source_args = [*engine._INPUT_OPTIONS, "-i", str(path)]
    graph, pins, keep, expected = [], [], [], []
    pieces = {c["at"]: c["files"] for c in clips}
    painted, captions = {}, False
    if main is not None:
        from app.services import clip_captions
        painted, captions = clip_captions.prepare(main, plan, clips, output.parent, w, h, progress)
    for row in plan.positions:
        a, b, v = row.start_frame, row.end_frame, row.replacement
        if not v:
            expected.extend(clock[a:b])
            if keep and keep[-1][1] == a:
                keep[-1] = (keep[-1][0], b)
            else:
                keep.append((a, b))
            continue
        for part in pieces[a]:
            file = media_path(part["key"])
            if media.stamp(file) != part["stamp"]:
                raise ValueError(clip_remix.STALE)
            idx = media._published_index(file, part["stamp"])
            local = media.clock(idx)
            x, y = part["start"] - part["base"], part["end"] - part["base"]
            if not 0 <= x < y < len(local):
                raise ValueError(clip_remix.UNAVAILABLE)
            # Normalize every slice against one donor clock, including VFR and cross-file views.
            offset = part["offset_ms"]
            factor = (clock[b] - clock[a]) / v.duration_ms
            first = clock[a] + offset * factor
            factor *= part.get("stretch", 1)
            mapped = [first + (t-local[x])*factor for t in local[x:y]]
            expected.extend(mapped)
            expression = f"round((PTS-STARTPTS)*{factor:.14f}+{first*1000:.6f})"
            if fixed := painted.get((part["key"], x, y)):
                file, idx = fixed
                x, y = 0, y-x
                expression = "'" + _clock_expr(mapped) + "'"
            i = len(pins) + 1
            pts = idx["frame_pts"]
            stop = pts[y] if y < len(pts) else idx["end_pts"]
            previous = bisect_left(idx["keyframes"], x) - 1
            source_args.extend(engine._INPUT_OPTIONS)
            if previous > 0:
                seek = pts[idx["keyframes"][previous]] * Fraction(*idx["time_base"])
                source_args.extend(["-seek_timestamp", "1", "-ss", f"{float(seek):.9f}"])
            source_args.extend(["-i", str(file)])
            graph.append(
                f"[{i}:{idx['video_stream']}]trim=start_pts={pts[x]}:end_pts={stop},"
                f"settb=AVTB,setpts={expression},"
                f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,{base}"
                + (",ass=voice.ass" if captions else "") + f"[d{i}]")
            pins.append(f"[d{i}]")
    expected.append(clock[-1])
    if not pins or any(a >= b for a, b in zip(expected, expected[1:])):
        raise ValueError("替换时间范围不完整，请重新匹配")
    if keep:
        expr = "+".join(f"between(n,{a},{b-1})" for a, b in keep)
        graph.append(f"[0:{info['video_stream']}]select='{expr}',setpts=PTS-{info['frame_pts'][0]},"
                     f"settb=AVTB,{base}[original]")
        pins.append("[original]")
    # Interleave by absolute PTS. concat would guess segment durations at VFR cut points.
    combine = f"interleave=n={len(pins)}:duration=longest" if len(pins) > 1 else "null"
    graph.append("".join(pins) + combine + ",split[master][small]")
    scale = "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2" if max(w, h) > 960 else "null"
    graph.append(f"[small]{scale}[proxy]")
    script = output.with_suffix(".filters")
    script.write_text(";".join(graph), encoding="utf8")
    audio, copied_seconds = _audio(path, info)
    # Preserve each PTS and set the final packet duration explicitly (there is no next PTS).
    last_ticks = round((expected[-1] - expected[-2]) * 90)
    def encode(pin, dest, crf):
        return ["-map", pin, *audio, "-map_metadata", "-1", "-fps_mode", "passthrough",
                "-bsf:v", f"setts=duration='if(eq(N,{len(expected)-2}),{last_ticks},DURATION)'",
                "-enc_time_base:v", "1/90000", "-c:v", "libx264",
                "-preset", "veryfast", "-threads:v", "3", "-crf", str(crf), "-bf", "0", "-g", "48",
                "-movflags", "+faststart", str(dest)]
    progress(30)
    engine._run([engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts", *source_args,
                 "-filter_complex_threads", "1", "-/filter_complex", str(script),
                 *encode("[master]", output, 17), *encode("[proxy]", preview, 23)], cwd=output.parent)
    progress(78)
    media.verify(output, expected, info["has_audio"], copied_seconds=copied_seconds)
    progress(90)
    media.verify(preview, expected, info["has_audio"], copied_seconds=copied_seconds)
    return len(expected) - 1


def process(job_id, progress):
    with database.SessionLocal() as db:
        job = db.get(ClipJob, job_id)
        inputs, plan = clip_remix.validate(db, job)
        source, result = inputs.main.source, job.result
        db.expunge_all()
    progress(15)
    folder = f"Remixes/{job_id}/{uuid4().hex}"
    root = media_path(folder)
    root.mkdir(parents=True)
    with TemporaryDirectory(dir=root) as temp:
        full, proxy = Path(temp) / "movie.mp4", Path(temp) / "preview.mp4"
        count = render(source, plan, result["inputs"]["clips"], full, proxy, progress, main=inputs.main)
        with database.SessionLocal() as db:
            clip_remix.validate(db, db.get(ClipJob, job_id))
        for file in (full, proxy):
            file.replace(root / file.name)
    return dict(result, folder=folder, frame_count=count,
                files={name: media.stamp(root / name) for name in ("movie.mp4", "preview.mp4")})
