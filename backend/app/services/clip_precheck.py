"""Local content review. Use the same movie clock for evidence and repairs."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from app.config import BACKEND_DIR
from app.services import clip_engine as engine, clip_voice


def inspect_video(source: Path):
    info = engine._probe(source, "-show_streams", "-show_format")
    streams = info.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if not video or video.get("disposition", {}).get("attached_pic"):
        raise ValueError("文件没有可用的视频轨")
    w, h = video.get("width", 0), video.get("height", 0)
    duration = float(video.get("duration") or info.get("format", {}).get("duration", 0))
    if not .15 <= duration <= 1800 or min(w, h) < 32 or max(w, h) > 4096:
        raise ValueError("请使用 30 分钟以内、最长边不超过 4096 像素的视频")
    if any(abs(item.get("rotation", 0)) == 90 for item in video.get("side_data_list", [])):
        w, h = h, w
    return dict(width=w, height=h, duration=round(duration, 3),
                audio=any(s["codec_type"] == "audio" for s in streams))


def screen_lines(data, duration):
    """Merge repeated detections on the same baseline, preserving individual text boxes."""
    rows = []
    step = data["interval"]
    for frame in data["frames"]:
        start = frame["time"]
        end = min(duration, round(start + step, 3))
        for line in frame["lines"]:
            if line["confidence"] < .65 or not line["text"].strip() or end <= start:
                continue
            box = line["box"]
            center = box["y"] + box["height"] / 2
            for row in reversed(rows):
                if start > row["end"] + .01 or start < row["end"] - .01:
                    continue
                prior = row["box"]
                if (line["text"] == row["text"] and abs(prior["x"] - box["x"]) < .08 and
                        abs(prior["y"] + prior["height"] / 2 - center) < .03):
                    row["end"] = end
                    break
            else:
                rows.append(dict(source="subtitle", start=start, end=end, **line))
    return rows


def analyze(source: Path, folder: Path):
    info = inspect_video(source)
    warnings, lines = [], []
    duration = info["duration"]
    if info["audio"]:
        audio = folder / "speech.wav"
        try:
            engine._run([engine._tool("ffmpeg"), "-v", "error", *engine._INPUT_OPTIONS, "-i", str(source),
                         "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-t", str(duration), str(audio)])
            for a, b, text in clip_voice._transcript(audio):
                start, end = max(0, a), min(b, duration)
                if text.strip() and start < end and math.isfinite(end):
                    lines.append(dict(source="voice", start=start, end=end, text=text))
            if not lines:
                warnings.append("未识别到口播，请回听原声")
        except (ValueError, OSError, engine.ClipEngineError):
            warnings.append("口播未检测，请检查本机 Whisper")
    python = Path(os.getenv("CLIP_OCR_PYTHON", "E:/Environment/ocr-venv/Scripts/python.exe"))
    output = folder / "screen.json"
    try:
        engine._run([str(python), "-I", str(BACKEND_DIR / "scripts" / "precheck_ocr.py"),
                     str(source), str(output), str(duration)], timeout=1200)
        data = json.loads(output.read_bytes())
        lines.extend(screen_lines(data, duration))
        if any(not f["decoded"] for f in data["frames"]):
            warnings.append("部分画面未能解码，请人工回看")
        info["interval"] = data["interval"]
    except (OSError, ValueError, engine.ClipEngineError):
        warnings.append("画面文字未检测，请检查本机 RapidOCR")
    return dict(**info, warnings=warnings, lines=sorted(lines, key=lambda x: x["start"]))
