"""Render local picture edits and intact audiovisual inserts on one output clock."""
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


def _soundtrack(graph, parts):
    # Preserve contiguous speech across local edits. Only whole inserts
    # switch the source. Cut against sample time, without changing speed.
    pins = []
    for n, (i, info, a, b) in enumerate(parts):
        pts = info["frame_pts"]
        first, stop = pts[a], pts[b] if b < len(pts) else info["end_pts"]
        seconds = float((stop-first)*Fraction(*info["time_base"]))
        pin = f"[{i}:{info['audio_stream']}]" if info["has_audio"] else ""
        expr = engine._audio_filter(info, first, stop)
        fade = min(.004, seconds/4)
        if n:
            expr += f",afade=t=in:d={fade:.7f}"
        if n+1 < len(parts):
            expr += f",afade=t=out:st={seconds-fade:.7f}:d={fade:.7f}"
        graph.append(f"{pin}{expr},aformat=sample_rates=48000:channel_layouts=stereo[voice{n}]")
        pins.append(f"[voice{n}]")
    graph.append("".join(pins) + f"concat=n={len(parts)}:v=0:a=1,asplit=2[audio0][audio1]")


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
    shift, voice, sound_start = 0., [], 0
    for row in plan.positions:
        a, b, v = row.start_frame, row.end_frame, row.replacement
        if not v:
            expected.extend(t+shift for t in clock[a:b])
            if keep and keep[-1][1] == a:
                keep[-1] = (keep[-1][0], b, shift)
            else:
                keep.append((a, b, shift))
            continue
        whole = getattr(v, "whole", None)
        if whole and len(pieces[a]) != 1:
            raise ValueError(clip_remix.UNAVAILABLE)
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
            factor = 1 if whole else (clock[b] - clock[a]) / v.duration_ms
            first = clock[a] + offset * factor
            factor *= part.get("stretch", 1)
            mapped = [first + (t-local[x])*factor for t in local[x:y]]
            expected.extend(t+shift for t in mapped)
            expression = f"round((PTS-STARTPTS)*{factor:.14f}+{first*1000:.6f})"
            if fixed := painted.get((part["key"], x, y)):
                file, idx = fixed
                x, y = 0, y-x
                expression = "'" + _clock_expr(mapped) + "'"
            i = len(pins) + 1
            if whole:
                if a > sound_start:
                    voice.append((0, info, sound_start, a))
                voice.append((i, idx, x, y))
                sound_start = b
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
                + (",ass=voice.ass" if captions and not whole else "")
                + f",setpts=PTS+({round(shift*1000)})[d{i}]")
            pins.append(f"[d{i}]")
        if whole:
            shift += v.duration_ms - (clock[b]-clock[a])
    expected.append(clock[-1]+shift)
    if not pins or any(a >= b for a, b in zip(expected, expected[1:])):
        raise ValueError("替换时间范围不完整，请重新匹配")
    if keep:
        expr = "+".join(f"between(n,{a},{b-1})" for a, b, _ in keep)
        offsets = "".join(f"+between(PTS,{round(clock[a]*1000)-2},{round(clock[b]*1000)-3})*({round(delta*1000)})"
                          for a, b, delta in keep if delta)
        graph.append(f"[0:{info['video_stream']}]select='{expr}',setpts=PTS-{info['frame_pts'][0]},"
                     f"settb=AVTB,setpts='PTS{offsets}',{base}[original]")
        pins.append("[original]")
    # Interleave by absolute PTS. concat would guess segment durations at VFR cut points.
    combine = f"interleave=n={len(pins)}:duration=longest" if len(pins) > 1 else "null"
    graph.append("".join(pins) + combine + ",split[master][small]")
    scale = "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2" if max(w, h) > 960 else "null"
    graph.append(f"[small]{scale}[proxy]")
    sound = info["has_audio"]
    if voice:
        if sound_start < info["frame_count"]:
            voice.append((0, info, sound_start, info["frame_count"]))
        sound = any(item["has_audio"] for _, item, _, _ in voice)
        if sound:
            _soundtrack(graph, voice)
        audio, copied_seconds = ["-an"], None
    else:
        audio, copied_seconds = _audio(path, info)
    script = output.with_suffix(".filters")
    script.write_text(";".join(graph), encoding="utf8")
    # Preserve each PTS and set the final packet duration explicitly (there is no next PTS).
    last_ticks = round((expected[-1] - expected[-2]) * 90)
    def encode(pin, dest, crf):
        track = (["-map", "[audio0]" if dest == output else "[audio1]", "-c:a", "aac", "-b:a", "160k"]
                 if voice and sound else audio)
        return ["-map", pin, *track, "-map_metadata", "-1", "-fps_mode", "passthrough",
                "-bsf:v", f"setts=duration='if(eq(N,{len(expected)-2}),{last_ticks},DURATION)'",
                "-enc_time_base:v", "1/90000", "-c:v", "libx264",
                "-preset", "veryfast", "-threads:v", "3", "-crf", str(crf), "-bf", "0", "-g", "48",
                "-movflags", "+faststart", str(dest)]
    progress(30)
    engine._run([engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts", *source_args,
                 "-filter_complex_threads", "1", "-/filter_complex", str(script),
                 *encode("[master]", output, 17), *encode("[proxy]", preview, 23)], cwd=output.parent)
    progress(78)
    media.verify(output, expected, sound, copied_seconds=copied_seconds)
    progress(90)
    media.verify(preview, expected, sound, copied_seconds=copied_seconds)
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
