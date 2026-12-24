"""Rebuild spoken captions on donor pictures, on the original movie's clock."""
from __future__ import annotations

import json
import os
import re
from collections import OrderedDict
from contextlib import ExitStack
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np

from app.services import clip_clean, clip_engine as engine, clip_library_media as media
from app.services.clip_inference import Processor, ROOT
from app.services.clip_lab_storage import media_path


# The single render worker can reuse successful scans across a batch. Never
# cache repaired media or negative results. A new file stamp forces a rescan.
_verified = OrderedDict()


def spoken(lines, positions):
    """Keep one cue across cuts. Only donor video streams get the ASS filter."""
    spans = [(p.start_ms, p.end_ms) for p in positions if p.replacement and not getattr(p.replacement, "whole", None)]
    cues = []
    for line in sorted(lines, key=lambda l: l["start_ms"]):
        if line.get("origin") == "screen" or line.get("is_speech") is False:
            continue
        text = line.get("edit") if line.get("edit") is not None else line["text"]
        a, b = line["start_ms"], line["end_ms"]
        if not text.strip() or a >= b or not any(a < y and x < b for x, y in spans):
            continue
        if cues and cues[-1][1] > a:
            cues[-1][1] = a
        cues.append([a, b, text.strip(), line["text"]])
    return [cue for cue in cues if cue[1] > cue[0]]


def reference(rows, cue):
    a, b, _, original = cue
    def score(r):
        mid = (r["start_ms"] + r["end_ms"])/2
        similarity = SequenceMatcher(None, original, r["text"]).ratio()
        return (similarity * 3 + r["confidence"] - abs(mid-(a+b)/2)/1500
                - abs(sum(r["box"][::2])-1))
    candidates = [r for r in rows if r["end_ms"] > a-1800 and r["start_ms"] < b+1800
                  and r["confidence"] >= .75 and not clip_clean.PROTECTED.search(r["text"])
                  and ((r["box"][1] > .5 and r["box"][3] <= .92 and r["box"][0] < .5 < r["box"][2])
                       or r["text"] == original)]
    return max(candidates, key=score, default=None)


def style(row, preview, w, h):
    # OCR boxes include outlines. Estimate character advance independently of the
    # box height so wide bold characters and narrow Chinese fonts keep their aspect.
    height, advance, cx, cy = min(.031*h, .064*w), .052*w, .5, .75
    colour, outline, bold, border = "FFFFFF", "000000", -1, .082
    if row:
        left, top, right, bottom = row["box"]
        cx, cy = (left+right)/2, (top+bottom)/2
        advance = (right-left)*w / max(1, units(row["text"]))
        height = min(.075*h, max(.018*h, min(.90*(bottom-top)*h, advance*1.08)))
        advance = max(.75*height, min(advance, height*1.25))
        preview.set(cv2.CAP_PROP_POS_MSEC, (row["start_ms"]+row["end_ms"])/2)
        ok, image = preview.read()
        if ok:
            ph, pw = image.shape[:2]
            crop = image[round(top*ph):round(bottom*ph), round(left*pw):round(right*pw)]
            if crop.size:
                # Prefer high-contrast glyph pixels, not a light or dark background.
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                kernel = np.ones((5, 5), np.uint8)
                light = (gray > 175) & (cv2.erode(gray, kernel) < 92)
                dark = (gray < 80) & (cv2.dilate(gray, kernel) > 170)
                bold = -1 if light.mean() > .14 else 0
                if light.mean() > .035:
                    pixels = crop[light]
                    rgb = np.percentile(pixels, 75, axis=0)
                    colour = "".join(f"{int(c):02X}" for c in rgb) if min(rgb) < 220 else "FFFFFF"
                elif dark.mean() > .06:
                    colour, outline = "000000", "FFFFFF"
                border = .085 if dark.mean() > .16 else .055 if dark.mean() > .055 else .032
    return height, advance, cx, cy, colour, outline, bold, border


def units(text):
    return sum(.55 if ch.isascii() else 1 for ch in text)


def stamp(ms):
    n = max(0, round(ms/10))
    return f"{n//360000}:{n//6000%60:02}:{n//100%60:02}.{n%100:02}"


def script(work, cues, dest, w, h):
    screen = work/"script-v1"/"screen.json"
    rows = json.loads(screen.read_bytes()) if screen.is_file() else []
    preview = cv2.VideoCapture(str(work/"preview.mp4")) if rows else None
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
             "ScaledBorderAndShadow: yes", "WrapStyle: 2", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
             "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
             "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
             "Style: Voice,Microsoft YaHei,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
             "-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1", "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    try:
        for cue in cues:
            a, b, text, _ = cue
            ref = reference(rows, cue)
            size, advance, cx, cy, fill, stroke, bold, border = style(ref, preview, w, h)
            text = re.sub(r"\s+", " ", text).translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))
            # Break long edited lines into successive legible phrases on the same baseline.
            chunks, chunk = [], ""
            for char in text:
                if chunk and units(chunk+char)*advance > .91*w:
                    chunks.append(chunk)
                    chunk = ""
                chunk += char
            chunks.append(chunk)
            elapsed = 0
            for chunk in chunks:
                half = min(.48, units(chunk)*advance/(2*w)+.02)
                x = round(max(half, min(cx, 1-half))*w)
                y = round(min(.91*h-size*.6, max(size*.6, cy*h)))
                tags = (rf"{{\pos({x},{y})\b{bold}\fs{round(size*1.28)}\fscx{round(100*advance/size)}"
                        rf"\bord{size*border:.2f}\1c&H{fill}&\3c&H{stroke}&}}")
                start = a + (b-a)*elapsed/len(text)
                elapsed += len(chunk)
                end = a + (b-a)*elapsed/len(text)
                lines.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},Voice,,0,0,0,,{tags}{chunk}")
    finally:
        if preview is not None:
            preview.release()
    dest.write_text("\n".join(lines)+"\n", encoding="utf-8")


def residual(detector, path, start, end, library=False):
    result = json.loads(detector.run(dict(path=str(path), start=start, end=end)))
    if not result:
        raise ValueError("替换素材画面检查未通过，请核对原料")
    rows = []
    for row in result["rows"]:
        x, y, r, b = row["box"]
        if library and clip_clean.overlay(row):
            rows.append(row)
            continue
        if not .5 <= y < b <= .92 or x >= .58 or r <= .42:
            continue
        if clip_clean.overlay(row) or (
                row["confidence"] >= .87 and x < .5 < r and .018 <= b-y <= .09
                and not clip_clean.PROTECTED.search(row["text"]) and re.search("[一-鿿]", row["text"])):
            rows.append(row)
    return rows


def clean(file, start, end, dest, detector, painter, *, library=False):
    rows = residual(detector, file, start, end, library)
    if not rows:
        return None
    info = media._published_index(file, media.stamp(file))
    times = media.clock(info)[start:end+1]
    # The local model reads images by frame number. The renderer restores the
    # original PTS, including for variable-rate inserts, after inpainting.
    lanes = [[] for _ in range(end-start)]
    for row in rows:
        x, y, r, b = row["box"]
        rect = [max(0, x-.02), max(0, y-.009), min(1, r+.02), min(.92, b+.009)]
        for i, t in enumerate(times[:-1]):
            if abs(t-times[row["frame"]]) <= 520:
                lanes[i].append(rect)
    rate = (end-start)*1000/(times[-1]-times[0])
    payload = dict(ffmpeg=engine._tool("ffmpeg"), source=str(file), start=start, end=end,
                   lanes=lanes, fps=f"{rate:.9f}", out=str(dest))
    if painter.run(payload) != "ok":
        raise ValueError("本地 ProPainter 去字幕失败，请检查模型或显存后重试")
    index = engine._index(dest)
    if index["frame_count"] != end-start or residual(detector, dest, 0, end-start, library):
        raise ValueError("ProPainter 处理后仍有字幕或帧数不符" + ("" if library else "，已停止叠字"))
    return dest, index


def processors(stack, ocr):
    pp = Path(os.environ.get("CLIP_PROPAINTER_ROOT") or ROOT/"data/clip-lab/pp-lab")
    detector = Processor(ocr, "scripts.clip_verify_shots")
    painter = Processor(pp/"env/Scripts/python.exe", "scripts.clip_paint_shots", str(pp/"repo"))
    stack.callback(detector.close)
    stack.callback(painter.close)
    return detector, painter


def prepare(main, plan, clips, folder, w, h, progress):
    cues = spoken(main.lines, plan.positions)
    if not cues:
        return {}, False
    script(media_path(main.source.work_key), cues, folder/"voice.ass", w, h)
    ocr = os.environ.get("CLIP_OCR_PYTHON") or "E:/Environment/ocr-venv/Scripts/python.exe"
    checked = {}
    with ExitStack() as stack:
        detector, painter = processors(stack, ocr)
        for n, clip in enumerate(clips):
            progress(15 + 15*n//len(clips))
            row = next(p for p in plan.positions if p.start_frame == clip["at"])
            if row.replacement.whole:
                continue
            if not any(a < row.end_ms and row.start_ms < b for a, b, *_ in cues):
                continue
            for part in clip["files"]:
                key = part["key"], part["start"]-part["base"], part["end"]-part["base"]
                if key in checked:
                    continue
                path = media_path(key[0])
                if media.stamp(path) != part["stamp"]:
                    raise ValueError("替换素材已变化，请重新匹配")
                signature = (path, *key[1:], part["stamp"], ocr)
                if signature in _verified:
                    _verified.move_to_end(signature)
                    continue
                checked[key] = clean(path, *key[1:], folder/f"paint-{len(checked)}.mp4", detector, painter)
                if checked[key] is None:
                    _verified[signature] = True
                    if len(_verified) > 512:
                        _verified.popitem(last=False)
    return checked, True
