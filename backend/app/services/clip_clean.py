"""Build versioned, non-destructive clean footage from local screen OCR."""
from __future__ import annotations

import json
import os
import re
import subprocess
import zipfile
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.services.clip_engine import (
    _INPUT_OPTIONS, _NO_WINDOW, _audio_trim, _load_index, _run, _streams, _tool,
)

BACKEND = Path(__file__).resolve().parents[2]
LOCAL = BACKEND / "data" / "clip-lab"
ENGINE = "temporal-migan-v2"
PROTECTED = re.compile(r"备案|网备|妆特字|妆字|仅供参考|效果因人|仅为演示|AI生成|人工智能生成", re.I)


def overlay(row):
    text = row["text"].strip()
    x, y, right, bottom = row["box"]
    height = bottom-y
    if (row["confidence"] < .8 or not .016 <= height <= .09 or bottom >= .92
            or right-x < .055 or PROTECTED.search(re.sub(r"\s", "", text))):
        return None
    # Exclude small signs, packaging and text on clothing. Prefer horizontal
    # Chinese overlays, centred bilingual captions and short title cards.
    if len(re.findall("[一-鿿]", text)) < 2:
        if not (y >= .60 and x < .45 < right and len(text) > 5
                or y < .32 and text.endswith(("!", "！"))):
            return None
    if y < .60 and re.match(r"^\d{1,2}[:：]\d{2}", text):
        return None
    if .32 < y < .60 and not (.5 < y and height > .036):
        return None
    pad_x = .017
    pad_y = .005
    if y < .12:
        pad_x, pad_y = .058, .011  # title glows and decorative stars
    elif (x < .18 and right < .5) or bottom > .85:
        pad_x, pad_y = .036, .009  # labels with a coloured background
    return [max(0, x-pad_x), max(0, y-pad_y), min(1, right+pad_x), min(.92, bottom+pad_y)]


def plan_regions(rows: list[dict], times: list[float], cuts: list[int]):
    """Cover caption changes between neighbouring OCR probes (500 ms apart)."""
    boxes = [[] for _ in times]
    previous_title = None
    bounds = [0, *cuts, len(times)]
    for row in sorted(rows, key=lambda r: r["start_ms"]):
        region = overlay(row)
        if region is None:
            continue
        margin = (row["end_ms"]-row["start_ms"])/2
        sample = max(0, bisect_right(times, row["start_ms"]+margin)-1)
        shot = bisect_right(cuts, sample)
        first = max(bounds[shot], bisect_left(times, row["start_ms"]-margin))
        stop = min(bounds[shot+1], bisect_left(times, row["end_ms"]+margin))
        # Extend only if no OCR sample could fit between this probe and
        # the shot boundary. A caption should not spill onto the next shot.
        if times[sample]-times[bounds[shot]] <= 2*margin:
            first = bounds[shot]
        if times[bounds[shot+1]-1]-times[sample] <= 2*margin:
            stop = bounds[shot+1]
        # A fixed title can survive cuts yet disappear from OCR on a very
        # bright background. Bridge a short gap only when both ends agree.
        if row["box"][1] < .12 and len(row["text"]) >= 5:
            if times[sample]-times[bounds[shot]] <= 3*margin:
                first = bounds[shot]
            if previous_title:
                last, rect, end = previous_title
                gap = row["start_ms"] - last["end_ms"]
                if (0 < gap <= 4000 and max(abs(a-b) for a, b in zip(rect, region)) < .05
                        and SequenceMatcher(None, row["text"], last["text"]).ratio() >= .7):
                    first = min(first, end)
            previous_title = row, region, stop
        for frame in range(first, stop):
            boxes[frame].append(region)
    # A short insert may have no probe at all. Continue a caption lane only
    # when present immediately on both sides of that unsampled interval.
    prev = None
    for i, current in enumerate(boxes):
        lines = [r for r in current if .60 < r[1] < .85]
        if not lines:
            continue
        if prev is not None and i > prev+1 and times[i]-times[prev] < 500:
            for a in boxes[prev]:
                for b in lines:
                    if abs(a[1]-b[1]) < .015 and abs(a[3]-b[3]) < .015:
                        for j in range(prev+1, i):
                            boxes[j].extend([a, b])
                        break
        prev = i
    return boxes


def render(source: Path, work: Path, cuts: list, rows: list, dest: Path, progress):
    python = Path(os.getenv("CLIP_CLEAN_PYTHON", LOCAL / "clean-venv/Scripts/python.exe"))
    model = Path(os.getenv("CLIP_CLEAN_MODEL", LOCAL / "models/migan.onnx"))
    if not python.is_file() or not model.is_file():
        raise RuntimeError("缺少本机去字幕环境或 MI-GAN 模型，请完成本机配置后重试")
    info = _load_index(work)
    recipe = dest / "regions.json"
    recipe.write_text(json.dumps({
        "engine": ENGINE, "cuts": cuts, "regions": plan_regions(rows, info["frame_times_ms"], cuts),
        "ocr": rows, "protected_bottom": .08,
    }, ensure_ascii=False), encoding="utf-8")
    cmd = [
        _tool("ffmpeg"), "-v", "error", "-nostdin", *_INPUT_OPTIONS, "-i", str(source),
        "-map", f"0:{info['video_stream']}", "-fps_mode", "passthrough",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    args = [str(python), "-I", str(BACKEND / "scripts/clip_inpaint.py"),
            str(work / "index.json"), str(recipe), str(dest / "render.mp4"), str(model)]
    # FFmpeg is the only process that parses an uploaded file. The isolated
    # inference runtime receives raw BGR frames and the server-created index.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=_NO_WINDOW) as decoder:
        try:
            with subprocess.Popen(args, stdin=decoder.stdout, stdout=subprocess.PIPE,
                                  creationflags=_NO_WINDOW) as painter:
                decoder.stdout.close()
                try:
                    for line in painter.stdout:
                        if line.strip().isdigit():
                            progress(12 + int(line)*73//info["frame_count"])
                    if painter.wait():
                        raise RuntimeError("本机去字幕修复失败，请检查模型和处理日志后重试")
                finally:
                    if painter.poll() is None:
                        painter.kill()
            if decoder.wait():
                raise RuntimeError("去字幕时无法完整读取成片")
        finally:
            if decoder.poll() is None:
                decoder.kill()


def _verify(path, count, sound):
    streams = _streams(path)
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    if (int(video.get("nb_frames") or 0) != count
            or sound and not any(s["codec_type"] == "audio" for s in streams)):
        raise RuntimeError("去字幕文件帧数或音轨不完整，请重试")


def package(source: Path, work: Path, dest: Path, source_id: int, name: str,
            version: int, cuts: list[int], progress, *, engine: str = ENGINE, protected=()) -> dict:
    """Split at forced IDRs losslessly. Keep even a single-frame shot."""
    info = _load_index(work)
    pts = info["frame_pts"] + [info["end_pts"]]
    times = info["frame_times_ms"] + [info["duration_ms"]]
    bounds = [0, *cuts, info["frame_count"]]
    silent = dest / "render.mp4"
    clean = dest / "clean.mp4"
    preview = dest / "preview.mp4"
    clips = dest / "clips"
    clips.mkdir(exist_ok=True)
    ffmpeg = [_tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-filter_threads", "1"]

    def mux(video, target, start, stop):
        audio = []
        if info["has_audio"]:
            audio = [*_INPUT_OPTIONS, "-i", str(source)]
        _run([*ffmpeg, "-copyts", "-i", str(video), *audio, "-map", "0:v:0", "-c:v", "copy",
              *_audio_trim(info, pts[start], pts[stop], 1),
              "-map_metadata", "-1", "-movflags", "+faststart", str(target)])
        _verify(target, stop-start, info["has_audio"])

    progress(85)
    mux(silent, clean, 0, bounds[-1])
    tb = Fraction(*info["time_base"])
    _run([*ffmpeg, "-i", str(silent), "-an", "-vf",
          "scale=w='min(iw,960)':h='min(ih,960)':force_original_aspect_ratio=decrease:force_divisible_by=2",
          "-fps_mode", "passthrough", "-enc_time_base:v", str(tb), "-c:v", "libx264",
          "-preset", "veryfast", "-crf", "20", "-threads:v", "3", "-bf", "0", "-g", "30",
          "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(preview)])
    _verify(preview, bounds[-1], False)
    progress(90)
    segments = []
    with TemporaryDirectory(dir=dest) as tmp:
        if cuts:
            _run([*ffmpeg, "-i", str(silent), "-map", "0:v:0", "-c:v", "copy",
                  "-f", "segment", "-segment_frames", ",".join(map(str, cuts)),
                  "-reset_timestamps", "1", "-segment_start_number", "1",
                  str(Path(tmp) / "%08d.mp4")])
        for n, (start, end) in enumerate(zip(bounds, bounds[1:]), 1):
            filename = f"clip_{n:08d}.mp4"
            mux(Path(tmp) / f"{n:08d}.mp4" if cuts else silent, clips / filename, start, end)
            segments.append({
                "index": n, "start_frame": start, "end_frame": end,
                "start_ms": times[start], "end_ms": times[end], "file": filename,
                "excluded": False, "keep_original": any(a <= start and end <= b for a, b in protected),
            })
            progress(90 + n*8//(len(cuts)+1))
    manifest = {
        "original_name": name, "source_id": source_id, "version": version, "engine": engine,
        "range_convention": "[start_frame, end_frame)", "frame_origin": 0,
        "has_audio": info["has_audio"], "cuts": cuts, "segments": segments, "protected": protected,
    }
    path = dest / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    with zipfile.ZipFile(dest / "clips.zip", "w", compression=zipfile.ZIP_STORED) as archive:
        archive.write(path, path.name)
        for segment in segments:
            archive.write(clips / segment["file"], segment["file"])
    silent.unlink()
    return {"engine": engine, "count": len(segments)}


def generate(source, revision, progress):
    from app.services.clip_lab_storage import media_path
    from app.services.clip_script import screen

    work = media_path(source.work_key)
    original = media_path(source.storage_key)
    rows = screen(work)
    if rows is None:
        raise RuntimeError("请先配置本机画面文字识别环境，再重试去字幕")
    key = f"Clean/{source.id}/v{revision.version}/{uuid4().hex}"
    dest = media_path(key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp)
        render(original, work, revision.cuts, rows, folder, progress)
        result = package(original, work, folder, source.id, source.original_name,
                         revision.version, revision.cuts, progress)
        folder.replace(dest)
    return {**result, "root": key}


def frame_jpeg(path: Path, times: list[float], n: int) -> bytes:
    """The rendered MP4 starts at zero and uses the original frame clock."""
    if not 0 <= n < len(times):
        raise IndexError
    # Accurate input seeking discards every frame before the requested
    # timestamp. Seek between the previous and requested PTS to avoid rounding.
    at = (times[n-1] + times[n]) / 2000 if n else 0
    data = _run([
        _tool("ffmpeg"), "-v", "error", "-nostdin", *_INPUT_OPTIONS, "-ss", f"{at:.9f}",
        "-i", str(path), "-an", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2",
        "-vf", "scale=iw:ih:out_range=full,format=yuvj420p", "-f", "image2pipe", "pipe:1",
    ])
    if not data:
        raise RuntimeError("无法解码去字幕帧")
    return data
