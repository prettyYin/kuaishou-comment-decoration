"""Local shot detection, original-frame inspection and frame-exact MP4 exports.

Frame numbers are zero-based presentation order. All ranges are half-open.
The original integer PTS and time base, never nominal FPS, drive media I/O.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from bisect import bisect_left
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Timer


class ClipEngineError(RuntimeError):
    """A media or tool failure suitable for display in the job details."""


ENGINE = "opencv-grid-v1"
RESIDUAL_FRAMES = 3
# Do not let uploaded playlists or concatenation instructions open other inputs.
_INPUT_OPTIONS = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,mpegts,mpeg,asf,mxf,ogg",
    "-threads", "2",
]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_TIMEOUT = 600
_LOG = logging.getLogger(__name__)


def _tool(name: str) -> str:
    variable = "CLIP_" + name.upper()
    configured = os.getenv(variable)
    if configured:
        binary = shutil.which(configured)
    else:
        binary = shutil.which(name)
        if not binary and os.name == "nt":
            binary = shutil.which(name, path="E:/Environment/ffmpeg/bin")
    if not binary:
        raise ClipEngineError(f"找不到 {name}，请配置 {variable} 或将工具目录加入 PATH。")
    return binary


def _run(args: list[str], timeout: int = _TIMEOUT, *, cwd: Path | None = None) -> bytes:
    try:
        result = subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, cwd=cwd,
            creationflags=_NO_WINDOW, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClipEngineError("处理视频超时，请检查文件时长或重试。") from exc
    except OSError as exc:
        raise ClipEngineError(f"无法启动 {Path(args[0]).name}，请检查程序路径和权限。") from exc
    if result.returncode:
        # Keep private source paths and codec diagnostics out of job responses.
        _LOG.error("%s: %s", Path(args[0]).name, result.stderr[:2048].decode("utf-8", "replace"))
        raise ClipEngineError("视频处理失败，请检查文件格式、完整性和 FFmpeg 编码器配置。")
    return result.stdout


def _probe(source: Path, *args: str) -> dict:
    raw = _run([
        _tool("ffprobe"), "-v", "error", *_INPUT_OPTIONS, *args,
        "-of", "json", str(source.resolve()),
    ])
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ClipEngineError("无法读取视频信息，请检查 FFprobe。") from exc


def _streams(source: Path) -> list[dict]:
    return _probe(
        source, "-show_entries",
        "stream=index,codec_type,width,height,time_base,start_pts,duration_ts,avg_frame_rate,"
        "nb_frames,sample_rate:stream_disposition=attached_pic:stream_side_data=rotation",
    ).get("streams", [])


def _index(source: Path) -> dict:
    streams = _streams(source)
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not video:
        raise ClipEngineError("此文件没有可用的视频轨。")
    frames = _probe(
        source, "-select_streams", str(video["index"]), "-show_frames",
        "-show_entries", "frame=best_effort_timestamp,key_frame,duration,pkt_duration",
    ).get("frames", [])
    if not frames:
        raise ClipEngineError("没有解码出视频帧。")
    try:
        tb = Fraction(video["time_base"])
        pts = [int(f["best_effort_timestamp"]) for f in frames]
    except (KeyError, ValueError, ZeroDivisionError) as exc:
        raise ClipEngineError("源视频缺少有效的逐帧时间戳。") from exc
    if tb <= 0 or any(a >= b for a, b in zip(pts, pts[1:])):
        raise ClipEngineError("视频帧时间戳重复或倒退，无法准确定位。")

    # The end of a VFR video must include the duration of the last sample.
    end = int(video.get("start_pts", pts[0])) + int(video.get("duration_ts", 0))
    if end <= pts[-1]:
        last = frames[-1]
        length = int(last.get("duration") or last.get("pkt_duration") or 0)
        if length <= 0 and len(pts) > 1:
            length = pts[-1] - pts[-2]
        if length <= 0:
            raise ClipEngineError("无法确定最后一帧的结束时间。")
        end = pts[-1] + length

    rotation = next((int(d["rotation"]) for d in video.get("side_data_list", [])
                     if "rotation" in d), 0)
    width, height = video["width"], video["height"]
    if rotation % 180 == 90:
        width, height = height, width
    duration = (end - pts[0]) * tb
    return {
        "width": width, "height": height, "fps": float(len(pts) / duration),
        "duration_ms": max(1, round(duration * 1000)), "frame_count": len(pts),
        "has_audio": audio is not None, "engine": ENGINE,
        "video_stream": video["index"], "audio_stream": audio["index"] if audio else None,
        "sample_rate": int(audio["sample_rate"]) if audio else None,
        "frame_pts": pts, "end_pts": end,
        "time_base": [tb.numerator, tb.denominator],
        "frame_times_ms": [round(float((p - pts[0]) * tb * 1000), 6) for p in pts],
        "keyframes": [i for i, frame in enumerate(frames) if frame["key_frame"]],
    }


def _load_index(work_dir: Path) -> dict:
    try:
        return json.loads((work_dir / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ClipEngineError("帧索引不可用，请重新分析该成片。") from exc


def _input(source: Path, info: dict, start: int = 0, seek: bool = True) -> list[str]:
    options = [
        _tool("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y",
        "-filter_threads", "1", "-copyts", *_INPUT_OPTIONS,
    ]
    # Seek only as an optimization. trim below still checks the exact original PTS.
    previous = bisect_left(info["keyframes"], start) - 1
    if seek and previous >= 0:
        key = info["keyframes"][previous]
        position = info["frame_pts"][key] * Fraction(*info["time_base"])
        if key > 0 and position > 0:
            options += ["-seek_timestamp", "1", "-ss", f"{float(position):.9f}"]
    return [*options, "-i", str(source.resolve()), "-map", f"0:{info['video_stream']}"]


def _detect(source: Path, info: dict, progress: Callable[[int], None] | None) -> tuple[list[int], dict]:
    """Score adjacent frames, then compare with the local motion on either side."""
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise ClipEngineError("缺少 OpenCV 或 NumPy，请安装视频检测依赖。") from exc

    width, height = (96, 144) if info["height"] > info["width"] else (144, 96)
    size = width * height * 3
    args = [
        *_input(source, info), "-an", "-vf", f"scale={width}:{height}:flags=area",
        "-pix_fmt", "bgr24", "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
    ]
    scores: list[float] = []
    area_valid: list[bool] = []
    reported = 0
    previous = previous_hist = None
    # Stream thumbnails one at a time. Never collect decoded frames for the entire clip.
    with TemporaryFile() as errors, subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=errors, creationflags=_NO_WINDOW,
    ) as process:
        assert process.stdout is not None
        timer = Timer(_TIMEOUT, process.kill)
        timer.start()
        try:
            while raw := process.stdout.read(size):
                if len(raw) != size:
                    raise ClipEngineError("检测输入存在未解码完整的帧。")
                frame = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                hist = cv2.calcHist([frame], [0, 1, 2], None, [8] * 3, [0, 256] * 3)
                if previous is not None:
                    delta = cv2.absdiff(frame, previous).max(axis=2)
                    cells = cv2.resize(delta, (8, 8), interpolation=cv2.INTER_AREA)
                    # Median discounts a narrow overlay without masking any fixed region.
                    motion = 0.65 * np.median(cells) + 0.35 * cells.mean()
                    color = cv2.compareHist(hist, previous_hist, cv2.HISTCMP_BHATTACHARYYA)
                    changed = cells >= 15
                    # Ignore changes isolated to one or two horizontal bands.
                    area_valid.append(bool(changed.sum() >= 16 and changed.any(axis=1).sum() >= 3))
                    scores.append(float(motion + 32 * color))
                previous, previous_hist = frame, hist
                tenth = min(10, (len(scores) + 1) * 10 // info["frame_count"])
                if progress and tenth > reported:
                    reported = tenth
                    progress(25 + 4 * tenth)
            code = process.wait()
        finally:
            timer.cancel()
            process.stdout.close()
            if process.poll() is None:
                process.kill()
        if code:
            errors.seek(0)
            _LOG.error("FFmpeg decode: %s", errors.read(2048).decode("utf-8", "replace"))
            raise ClipEngineError("视频解码失败或超时，请检查文件完整性及处理进程日志。")
    if len(scores) + 1 != info["frame_count"]:
        raise ClipEngineError("解码帧数与帧索引不一致，请检查源文件。")

    # Compare each boundary separately even for consecutive hits (a 1-frame insert).
    cuts = []
    for i, score in enumerate(scores):
        if not area_valid[i] or score < 24:
            continue
        nearby = scores[max(0, i - 5):i] + scores[i + 1:i + 6]
        baseline = float(np.median(nearby)) if nearby else 0
        if score >= min(95, 2.4 * baseline + 12):
            cuts.append(i + 1)
    trace = {
        "opencv": cv2.__version__, "numpy": np.__version__,
        "width": width, "height": height, "pixel_format": "bgr24",
        # Align all diagnostic arrays to the zero-based frame index.
        "scores": [0, *scores], "area_valid": [False, *area_valid],
    }
    return cuts, trace


def _get_jpeg(source: Path, info: dict, index: int) -> bytes:
    if type(index) is not int or not 0 <= index < info["frame_count"]:
        raise IndexError("帧号超出成片范围。")
    pts = info["frame_pts"][index]
    for seek in (True, False):
        jpeg = _run([
            *_input(source, info, index, seek), "-an",
            "-vf", f"trim=start_pts={pts}:end_pts={pts + 1},setpts=PTS-STARTPTS,"
            "scale=iw:ih:out_range=full,format=yuvj420p",
            "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "pipe:1",
        ])
        if jpeg:
            return jpeg
    raise ClipEngineError(f"未能解码第 {index} 帧，请重建索引。")


def frame_jpeg(source: Path, work_dir: Path, index: int) -> bytes:
    """Read a displayed frame directly from the source independently of the proxy."""
    return _get_jpeg(source, _load_index(work_dir), index)


def _audio_filter(info: dict, first: int, stop: int) -> str:
    # Cut both streams against the same absolute clock and preserve delayed onset.
    tb = Fraction(*info["time_base"])
    samples = round((stop - first) * tb * 48000)
    if not info["has_audio"]:
        return f"anullsrc=r=48000:cl=stereo,atrim=end_sample={samples}"
    rate = info["sample_rate"]
    a0, a1 = round(first * tb * rate), round(stop * tb * rate)
    return (f"asettb=1/{rate},atrim=start_pts={a0}:end_pts={a1},asetpts=PTS-({a0}),"
            f"aresample=48000:async=1:first_pts=0,apad=whole_len={samples},atrim=end_sample={samples}")


def _audio_trim(info: dict, first: int, stop: int, input_id: int = 0) -> list[str]:
    if not info["has_audio"]:
        return []
    return [
        "-map", f"{input_id}:{info['audio_stream']}", "-af", _audio_filter(info, first, stop),
        "-c:a", "aac", "-b:a", "160k", "-ac", "2",
    ]


def _encode(source: Path, info: dict, start: int, end: int, target: Path, *, preview=False) -> None:
    first = info["frame_pts"][start]
    stop = info["end_pts"] if end == info["frame_count"] else info["frame_pts"][end]
    tb = Fraction(*info["time_base"])
    filters = [f"trim=start_pts={first}:end_pts={stop}", "setpts=PTS-STARTPTS"]
    if preview and max(info["width"], info["height"]) > 960:
        filters.append("scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2")
    filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    video = [
        "-vf", ",".join(filters), "-fps_mode", "passthrough", "-enc_time_base:v", str(tb),
        "-c:v", "libx264", "-preset", "veryfast", "-threads:v", "2",
        "-crf", "23" if preview else "17", "-pix_fmt", "yuv420p", "-bf", "0", "-g", "48",
    ]
    audio = _audio_trim(info, first, stop)
    for seek in (True, False):
        _run([
            *_input(source, info, start, seek), *video, *audio,
            "-map_metadata", "-1", "-movflags", "+faststart", str(target),
        ])
        streams = _streams(target)
        count = next((s.get("nb_frames") for s in streams if s["codec_type"] == "video"), None)
        if int(count or 0) == end - start:
            return
    raise ClipEngineError(f"第 {start} 至 {end-1} 帧的导出数量不符，已停止发布。")


def analyze(
    source: Path, work_dir: Path, *, progress: Callable[[int], None] | None = None,
) -> dict:
    """Write playback assets and a full frame index, returning only summary fields."""
    if not source.is_file():
        raise ClipEngineError("源视频文件不存在。")
    info = _index(source)
    if progress:
        progress(25)
    info["cuts"], info["detection"] = _detect(source, info, progress)
    work_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="analyze-", dir=work_dir) as name:
        temporary = Path(name)
        (temporary / "cover.jpg").write_bytes(_get_jpeg(source, info, 0))
        if progress:
            progress(70)
        _encode(source, info, 0, info["frame_count"], temporary / "preview.mp4", preview=True)
        if progress:
            progress(90)
        (temporary / "index.json").write_text(json.dumps(info, separators=(",", ":")), encoding="utf-8")
        for filename in ("preview.mp4", "cover.jpg", "index.json"):
            (temporary / filename).replace(work_dir / filename)
    return {k: info[k] for k in (
        "width", "height", "fps", "duration_ms", "frame_count", "has_audio", "cuts", "engine",
    )}


def export_clips(
    source: Path, work_dir: Path, cuts: list[int], output_dir: Path, *,
    progress: Callable[[int], None] | None = None,
) -> list[Path]:
    """Export only the supplied revision, omitting isolated 1–3 frame segments."""
    info = _load_index(work_dir)
    bounds = [0, *cuts, info["frame_count"]]
    if any(type(n) is not int for n in cuts) or any(a >= b for a, b in zip(bounds, bounds[1:])):
        raise ValueError("切点必须严格递增，且不能包含首帧和片尾。")
    spans = [(n, start, end) for n, (start, end) in enumerate(zip(bounds, bounds[1:]), 1)
             if end - start > RESIDUAL_FRAMES]
    reported = 15
    if progress:
        progress(reported)
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    with TemporaryDirectory(prefix="export-", dir=output_dir) as name:
        for number, start, stop in spans:
            dest = output_dir / f"clip_{number:08d}.mp4"
            if dest.resolve() == source.resolve():
                raise ClipEngineError("导出目标不能覆盖源视频。")
            _encode(source, info, start, stop, Path(name) / dest.name)
            paths.append(dest)
            percent = 15 + 75 * len(paths) // len(spans)
            if progress and percent > reported:
                reported = percent
                progress(reported)
        for dest in paths:
            (Path(name) / dest.name).replace(dest)
    return paths
