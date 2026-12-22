"""Small preview sheets for fast browsing. Original-frame inspection stays independent."""
from __future__ import annotations

import json
import logging
from bisect import bisect_left
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.clip_engine import ClipEngineError, _load_index, _run, _tool

LOG = logging.getLogger(__name__)
MANIFEST = "thumbnails-v1.json"
COLUMNS = 8
MAX_ROWS = 16


def sheet_name(page: int) -> str:
    return f"thumbnails-v1-{page}.jpg"


def _samples(info: dict, cuts: list[int]) -> list[int]:
    # Align with the shot list's inclusive midpoint, even on a VFR source.
    times = info["frame_times_ms"]
    bounds = [0, *cuts, len(times)]
    frames = set()
    for start, end in zip(bounds, bounds[1:]):
        frames.update((start, (start + end - 1) // 2))
        stop = times[end] if end < len(times) else info["duration_ms"]
        # Longer takes need additional samples when the timeline is zoomed.
        count = min(42, round((stop - times[start]) / 3000))
        if count > 1:
            for i in range(count):
                target = times[start] + (stop - times[start]) * (i + 0.5) / count
                frames.add(min(end - 1, bisect_left(times, target, start, end)))
    return sorted(frames)


def _select(frames: list[int]) -> str:
    # FFmpeg has a finite expression nesting depth. Split larger lists into a
    # balanced tree so a preview with hundreds of shots still needs one decode.
    if len(frames) <= 16:
        return "(" + "+".join(f"eq(n\\,{f})" for f in frames) + ")"
    mid = len(frames) // 2
    return f"if(lt(n\\,{frames[mid]})\\,{_select(frames[:mid])}\\,{_select(frames[mid:])})"


def _build(work: Path, cuts: list[int]) -> None:
    info = _load_index(work)
    frames = _samples(info, cuts)
    pages = (len(frames) - 1) // (MAX_ROWS * COLUMNS) + 1
    rows = (len(frames) - 1) // (pages * COLUMNS) + 1
    filters = (
        f"select={_select(frames)},"
        "scale=256:256:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=area,"
        f"tile={COLUMNS}x{rows}"
    )
    with TemporaryDirectory(dir=work, prefix="thumbs-") as name:
        tmp = Path(name)
        args = ["-vf", filters]
        if len(filters) > 16000:
            script = tmp / "select.txt"
            script.write_text(filters, encoding="ascii")
            args = ["-/filter:v", str(script)]
        _run([
            _tool("ffmpeg"), "-v", "error", "-nostdin", "-threads", "2",
            "-i", str(work / "preview.mp4"), "-an", *args, "-fps_mode", "passthrough",
            "-c:v", "mjpeg", "-q:v", "4", "-start_number", "0", "-f", "image2",
            str(tmp / "%d.jpg"),
        ])
        if len(list(tmp.glob("*.jpg"))) != pages:
            raise ClipEngineError("缩略图页数与抽帧数量不符")
        for page in range(pages):
            (tmp / f"{page}.jpg").replace(work / sheet_name(page))
        # Publish the manifest last. An interruption cannot expose partial pages.
        (tmp / MANIFEST).write_text(json.dumps({
            "frames": frames, "columns": COLUMNS, "rows": rows,
        }, separators=(",", ":")), encoding="utf-8")
        (tmp / MANIFEST).replace(work / MANIFEST)


def ensure_thumbnails(work: Path, cuts: list[int]) -> None:
    """A cache failure must never invalidate a usable analysis or block playback."""
    manifest = work / MANIFEST
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            capacity = data["columns"] * data["rows"]
            if data["frames"] and all((work / sheet_name(i // capacity)).is_file()
                                      for i in range(0, len(data["frames"]), capacity)):
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        manifest.unlink(missing_ok=True)
        _build(work, cuts)
    except (ClipEngineError, OSError, KeyError, ValueError, IndexError):
        LOG.warning("缩略图生成失败，仍可按需读取原帧", exc_info=True)
