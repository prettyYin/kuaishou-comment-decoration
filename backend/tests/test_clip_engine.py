"""Real FFmpeg integration tests using locally generated, known-boundary videos."""

from __future__ import annotations

import json
import subprocess
import wave
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.services import clip_engine as engine
from app.services import clip_thumbnails as thumbs


@pytest.fixture()
def ffmpeg() -> str:
    try:
        engine._tool("ffprobe")
        return engine._tool("ffmpeg")
    except engine.ClipEngineError:
        pytest.skip("Integration tests require ffmpeg and ffprobe")


def _ff(ffmpeg: str, *args, raw: bytes = b"") -> bytes:
    return subprocess.run(
        [ffmpeg, "-v", "error", "-y", *map(str, args)], input=raw, check=True,
        capture_output=True, timeout=30,
    ).stdout


def _source(ffmpeg: str, tmp_path: Path, colors: list[int], *, audio: bool = False) -> Path:
    # Each frame has one bright RGB channel, making misplaced frames observable.
    frames = np.zeros((len(colors), 96, 64, 3), dtype=np.uint8)
    frames[np.arange(len(colors)), :, :, colors] = 245
    out = tmp_path / "遮瑕 试片.video"
    extra = []
    if audio:
        track = tmp_path / "tones.wav"
        hz = np.repeat([400, 700, 1000], [36 * 1600, 48 * 1600, 96 * 1600])
        signal = np.sin(np.cumsum(hz) * 2 * np.pi / 48000) * 10000
        with wave.open(str(track), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(signal.astype("<i2").tobytes())
        extra = ["-i", track, "-c:a", "aac"]
    _ff(
        ffmpeg, "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "64x96",
        "-framerate", "30", "-i", "pipe:0", *extra, "-c:v", "libx264", "-g", "12",
        "-pix_fmt", "yuv420p", "-f", "mp4", out, raw=frames.tobytes(),
    )
    return out


def _decoded_colors(ffmpeg: str, path: Path) -> list[int]:
    raw = _ff(ffmpeg, "-i", path, "-an", "-pix_fmt", "rgb24",
              "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1")
    pixels = np.frombuffer(raw, np.uint8).reshape(-1, 96, 64, 3)
    return pixels.mean(axis=(1, 2)).argmax(axis=1).tolist()


def _audio(ffmpeg: str, path: Path):
    data = _ff(ffmpeg, "-i", path, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1")
    return np.frombuffer(data, "<i2").astype(float)


def test_thumbnail_sheets_match_shot_frames_across_pages(ffmpeg, tmp_path):
    colors = [i % 3 for i in range(137)]
    source = _source(ffmpeg, tmp_path, colors)
    work = tmp_path / "index"
    engine.analyze(source, work)
    cuts = list(range(1, len(colors)))
    thumbs.ensure_thumbnails(work, cuts)
    path = work / thumbs.MANIFEST
    manifest = json.loads(path.read_text())
    assert manifest["frames"] == list(range(len(colors)))
    capacity = manifest["rows"] * manifest["columns"]
    assert capacity < len(colors)
    for i in range(2):
        image = cv2.imdecode(np.frombuffer((work / thumbs.sheet_name(i)).read_bytes(), np.uint8), 1)
        height = image.shape[0] // manifest["rows"]
        width = image.shape[1] // manifest["columns"]
        for index, color in enumerate(colors[i * capacity:(i + 1) * capacity]):
            row, column = divmod(index, manifest["columns"])
            rgb = image[row * height + height // 2, column * width + width // 2, ::-1]
            assert rgb.argmax() == color and rgb[color] > 210
    old = path.stat().st_mtime_ns
    thumbs.ensure_thumbnails(work, [7, 21])
    assert path.stat().st_mtime_ns == old  # edits reuse the immutable preview
    (work / thumbs.sheet_name(1)).unlink()
    thumbs.ensure_thumbnails(work, cuts)
    assert (work / thumbs.sheet_name(1)).is_file()


def test_thumbnail_failure_preserves_preview(tmp_path):
    (tmp_path / "preview.mp4").write_bytes(b"preview")
    thumbs.ensure_thumbnails(tmp_path, [])
    assert not (tmp_path / thumbs.MANIFEST).exists()
    assert (tmp_path / "preview.mp4").read_bytes() == b"preview"


def test_exact_saved_revision_and_synchronised_audio(ffmpeg, tmp_path):
    colors = [0] * 36 + [1] * 48 + [2] * 96
    source = _source(ffmpeg, tmp_path, colors, audio=True)
    original = source.read_bytes()
    work = tmp_path / "index"
    states = []
    result = engine.analyze(source, work, progress=states.append)
    assert states == sorted(set(states)) and states[0] == 25 and states[-1] == 90
    trace = json.loads((work / "index.json").read_text())["detection"]
    assert len(trace["scores"]) == len(trace["area_valid"]) == len(colors)
    assert trace["scores"][36] > trace["scores"][35]
    assert result["frame_count"] == 180 and result["duration_ms"] == 6000
    assert (result["width"], result["height"], result["has_audio"]) == (64, 96, True)
    assert result["cuts"] == [36, 84]
    assert _decoded_colors(ffmpeg, work / "preview.mp4") == colors
    assert (work / "cover.jpg").read_bytes().startswith(b"\xff\xd8")
    for i in (0, 35, 36, 83, 84, 179):
        jpeg = engine.frame_jpeg(source, work, i)
        bgr = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert bgr[..., ::-1].mean(axis=(0, 1)).argmax() == colors[i]
    for i in (-1, 180):
        with pytest.raises(IndexError):
            engine.frame_jpeg(source, work, i)

    # A one-frame shift in the draft must not leak into a later corrected export.
    early = engine.export_clips(source, work, [36, 85], tmp_path / "draft")
    assert _decoded_colors(ffmpeg, early[1]) == [1] * 48 + [2]
    states.clear()
    files = engine.export_clips(source, work, [36, 84], tmp_path / "confirmed", progress=states.append)
    assert states == [15, 40, 65, 90]
    assert len(files) == 3
    for i, path in enumerate(files):
        count = [36, 48, 96][i]
        assert _decoded_colors(ffmpeg, path) == [i] * count
        audio = _audio(ffmpeg, path)
        assert abs(len(audio) - count * 1600) < 1024
        peak = np.abs(np.fft.rfft(audio)).argmax() * 48000 / len(audio)
        assert peak == pytest.approx([400, 700, 1000][i], abs=2)
    assert source.read_bytes() == original


def test_one_to_three_frame_inserts_and_real_four_frame_shot(ffmpeg, tmp_path):
    # Head 1, interior 2, tail 3. A 4-frame independent shot must survive.
    source = _source(ffmpeg, tmp_path, [2] + [0] * 24 + [1] * 2 + [2] * 4 + [0] * 20 + [1] * 3)
    result = engine.analyze(source, tmp_path)
    assert result["cuts"] == [1, 25, 27, 31, 51]
    assert result == engine.analyze(source, tmp_path / "fresh-run")
    assert not result["has_audio"]
    files = engine.export_clips(source, tmp_path, result["cuts"], tmp_path / "clips")
    assert [f.name for f in files] == [f"clip_{k:08d}.mp4" for k in [2, 4, 5]]
    assert [_decoded_colors(ffmpeg, f) for f in files] == [[0] * 24, [2] * 4, [0] * 20]
    assert not any(s["codec_type"] == "audio" for s in engine._streams(files[0]))
    for cuts in ([0], [54], [13, 13], [20, 1], [4.5], [True]):
        with pytest.raises(ValueError):
            engine.export_clips(source, tmp_path, cuts, tmp_path / "invalid")
    assert engine.export_clips(source, tmp_path, list(range(3, 54, 3)), tmp_path / "none") == []


def test_single_frame_insert_does_not_merge_with_neighbouring_overlay(ffmpeg, tmp_path):
    source = tmp_path / "overlay.mp4"
    _ff(
        ffmpeg, "-f", "lavfi", "-i", "color=black:size=64x96:r=30:d=1",
        "-vf", "drawbox=y=72:h=24:color=white:t=fill:enable='between(n,5,10)',"
        "drawbox=color=white:t=fill:enable='eq(n,15)'", "-c:v", "libx264", source,
    )
    result = engine.analyze(source, tmp_path)
    assert result["cuts"] == [15, 16]
    files = engine.export_clips(source, tmp_path, result["cuts"], tmp_path / "clips")
    assert [int(engine._streams(path)[0]["nb_frames"]) for path in files] == [15, 14]


def test_vfr_original_pts_and_audio_intervals(ffmpeg, tmp_path):
    source = tmp_path / "vfr.mp4"
    _ff(
        ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=96x128:r=30:d=1",
        "-f", "lavfi", "-i", "sine=frequency=400:duration=1.5",
        "-vf", "setpts='if(lt(N,10),N,if(lt(N,20),2*N-10,N+10))'",
        "-fps_mode", "passthrough", "-g", "4", "-bf", "0", "-c:v", "libx264", source,
    )
    result = engine.analyze(source, tmp_path)
    data = json.loads((tmp_path / "index.json").read_text())
    assert (result["duration_ms"], result["frame_count"]) == (1333, 30)
    assert data["frame_times_ms"][13] == pytest.approx(16 / 30 * 1000)
    assert data["frame_times_ms"][24] == pytest.approx(34 / 30 * 1000)
    assert len(set(np.diff(data["frame_pts"]))) == 2
    files = engine.export_clips(source, tmp_path, [13, 24], tmp_path / "exports")
    assert len(files) == 3
    for path, length, count in zip(files, [16, 18, 6], [13, 11, 6]):
        video, audio = engine._streams(path)
        assert int(video["nb_frames"]) == count
        for stream in (video, audio):
            seconds = stream["duration_ts"] * Fraction(stream["time_base"])
            assert float(seconds) == pytest.approx(length / 30, abs=0.001)


def test_rotated_video_with_offset_and_delayed_audio(ffmpeg, tmp_path):
    raw, source = tmp_path / "raw.mp4", tmp_path / "rotated.mp4"
    _ff(
        ffmpeg, "-f", "lavfi", "-i", "testsrc2=size=128x64:r=30:d=1",
        "-f", "lavfi", "-i", "sine=frequency=400:duration=0.54",
        "-vf", "setpts=PTS+0.3/TB", "-af", "asetpts=PTS+0.50/TB",
        "-fps_mode", "passthrough", "-g", "4", "-bf", "3", "-c:v", "libx264", raw,
    )
    _ff(ffmpeg, "-i", raw, "-copyts", "-map", "0", "-metadata:s:v:0", "rotate=90",
        "-c", "copy", source)
    # Recent FFmpeg requires an input display matrix when the metadata key is ignored.
    if not engine._streams(source)[0].get("side_data_list"):
        _ff(ffmpeg, "-display_rotation", "90", "-i", raw, "-copyts", "-map", "0", "-c", "copy", source)
    result = engine.analyze(source, tmp_path)
    assert (result["width"], result["height"]) == (64, 128)
    pts = json.loads((tmp_path / "index.json").read_text())
    assert pts["frame_times_ms"][0] == 0 and pts["frame_pts"][0] > 0
    jpeg = engine.frame_jpeg(source, tmp_path, 12)
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert image.shape[:2] == (128, 64)
    audio = _audio(ffmpeg, tmp_path / "preview.mp4")
    assert np.abs(audio[:7200]).max() < 100
    assert np.abs(audio[12000:24000]).max() > 1000


def test_rejects_invalid_media_and_missing_tool(ffmpeg, tmp_path, monkeypatch):
    source = tmp_path / "corrupt.mp4"
    source.write_bytes(b"Not a valid input stream")
    with pytest.raises(engine.ClipEngineError) as failure:
        engine.analyze(source, tmp_path)
    assert str(source) not in str(failure.value)
    monkeypatch.setenv("CLIP_FFPROBE", str(tmp_path / "missing"))
    with pytest.raises(engine.ClipEngineError, match="CLIP_FFPROBE"):
        engine.analyze(source, tmp_path)
    assert not (tmp_path / "index.json").exists()


@pytest.mark.parametrize("audio", [False, True])
def test_clean_preserves_short_shots_and_original_clock(tmp_path, ffmpeg, audio):
    from zipfile import ZipFile

    from app.services import clip_clean

    colors = [1, 2, 0, 1, 2, 0, 1, 2, 0, 1, 0]
    source = _source(ffmpeg, tmp_path, colors, audio=audio)
    original = source.read_bytes()
    info = engine._index(source)
    (tmp_path / "index.json").write_text(json.dumps(info))
    # Substitute an all-intra silent render so CI only needs FFmpeg.
    _ff(ffmpeg, "-i", source, "-an", "-c:v", "libx264", "-g", "1", tmp_path / "render.mp4")
    cuts = [1, 3, 6, 10]
    result = clip_clean.package(source, tmp_path, tmp_path, 2, "原片.mp4", 5, cuts, lambda _: None)
    assert result["count"] == 5 and source.read_bytes() == original
    assert _decoded_colors(ffmpeg, tmp_path / "clean.mp4") == colors
    assert _decoded_colors(ffmpeg, tmp_path / "preview.mp4") == colors
    for n in (0, 1, 4, 9, 10):
        jpeg = clip_clean.frame_jpeg(tmp_path / "clean.mp4", info["frame_times_ms"], n)
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert img.mean(axis=(0, 1))[::-1].argmax() == colors[n]
    with ZipFile(tmp_path / "clips.zip") as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["cuts"] == cuts and manifest["has_audio"] == audio
        assert len(manifest["segments"]) == 5
        restored = []
        for seg in manifest["segments"]:
            file = tmp_path / "clips" / seg["file"]
            assert archive.read(seg["file"]) == file.read_bytes()
            assert not seg["excluded"] and engine._index(file)["has_audio"] == audio
            restored.extend(_decoded_colors(ffmpeg, file))
        assert restored == colors


def test_local_clean_renderer_vfr(ffmpeg, tmp_path):
    """Run the real isolated model when the local test setup is installed."""
    import os

    from app.services import clip_clean

    python = Path(os.getenv("CLIP_CLEAN_PYTHON", clip_clean.LOCAL / "clean-venv/Scripts/python.exe"))
    model = Path(os.getenv("CLIP_CLEAN_MODEL", clip_clean.LOCAL / "models/migan.onnx"))
    if not python.is_file() or not model.is_file():
        pytest.skip("Local MI-GAN environment required")
    source = tmp_path / "source.mp4"
    _ff(ffmpeg, "-f", "lavfi", "-i", "color=c=gray:s=240x432:r=30:d=1",
        "-vf", "drawbox=x=70:y=315:w=100:h=10:c=white:t=fill,setpts='if(lt(N,15),N,15+2*(N-15))'",
        "-fps_mode", "vfr", "-c:v", "libx264", source)
    info = engine._index(source)
    assert len(set(np.diff(info["frame_pts"]))) > 1
    (tmp_path / "index.json").write_text(json.dumps(info))
    cuts = [1, 15, 21, 29]
    rows = [dict(text="字幕示范", box=[.28, .72, .72, .76], confidence=.95,
                 start_ms=t, end_ms=t+500) for t in (0, 500, 1000)]
    clip_clean.render(source, tmp_path, cuts, rows, tmp_path, lambda _: None)
    result = tmp_path / "render.mp4"
    rendered = engine._index(result)
    assert rendered["frame_times_ms"] == info["frame_times_ms"]
    assert rendered["duration_ms"] == info["duration_ms"]
    assert set(cuts) <= set(rendered["keyframes"])
    pixels = _ff(ffmpeg, "-ss", "0.15", "-i", result, "-frames:v", "1",
                 "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1")
    frame = np.frombuffer(pixels, np.uint8).reshape(432, 240)
    assert frame[316:324, 80:160].mean() < 220
    assert abs(frame[0:20].mean() - 128) < 5


@pytest.mark.parametrize(("shot", "protected"), [
    (2, []), (None, []), (None, [[36, 84]]), (None, [[0, 36], [84, 180]]),
    (None, [[36, 84], [84, 180]]),
])
def test_mediakit_local_round_trip(ffmpeg, tmp_path, monkeypatch, shot, protected):
    """Only the HTTP boundary is simulated. Encode, timestamps, audio and ZIP are real."""
    from types import SimpleNamespace
    from zipfile import ZipFile
    from app.config import settings
    from app.services import clip_volcengine as volc

    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "CLIP_CLEAN", True)
    colors = [0]*36 + [1]*48 + [2]*96
    source = _source(ffmpeg, tmp_path, colors, audio=True)
    engine.analyze(source, tmp_path / "index")
    model = SimpleNamespace(id=1, original_name=source.name, storage_key=source.name, work_key="index")
    rev = SimpleNamespace(version=1, cuts=[36, 84])
    monkeypatch.setattr(volc, "_key", lambda db, name: "test" if name == "mediakit" else None)
    expected = colors[36:84] if shot else colors
    uploaded = [c for n, c in enumerate(expected) if not any(a <= n < b for a, b in protected)]
    checkpoints, files = [], []

    def call(key, url, body=None):
        assert key == "test"
        if url.endswith("/request-media-upload-url"):
            return {"success": True, "result": {"file_id": "mediakit://file", "method": "PUT",
                    "upload_url": "https://upload.volcvod.com/fixture", "upload_headers": []}}
        if url.endswith("/erase-video-subtitle-pro"):
            assert body["client_token"] == "token" and body["video_url"] == "mediakit://file"
            assert body["mode"] == "Subtitle"
            return {"task_id": "task"}
        assert url == volc.MEDIA + "/tasks/task" and body is None
        return {"status": "completed", "created_at": 100, "finished_at": 111,
                "result": {"video_url": "https://result.volcvod.com/fixture", "duration": len(uploaded)/30}}

    def transfer(url, path, *, upload_headers=None):
        if upload_headers is not None:
            assert not engine._index(path)["has_audio"]
            assert _decoded_colors(ffmpeg, path) == uploaded
            files.append(path.read_bytes())
        else:
            assert checkpoints[-1]["task_id"] == "task"
            path.write_bytes(files[0])

    monkeypatch.setattr(volc, "_call", call)
    monkeypatch.setattr(volc, "transfer", transfer)
    result = volc.process(model, rev, {"token": "token", "shot": shot, "protected": protected},
                          lambda _: None, checkpoints.append)
    assert result["protected"] == checkpoints[0]["protected"] == protected
    target = tmp_path / result["root"]
    assert result["shot"] == shot and len(files) == 1
    assert result["timing"]["cloud_s"] == 11 and result["timing"]["total_s"] > 0
    assert result["timing"]["duration_s"] == len(uploaded)/30
    assert "volcvod" not in str(result)
    assert _decoded_colors(ffmpeg, target / "clean.mp4") == expected
    assert engine._index(target / "clean.mp4")["duration_ms"] == round(len(expected) * 1000 / 30)
    audio = _audio(ffmpeg, target / "clean.mp4")
    assert abs(len(audio) - len(expected)*1600) < 1024 and audio.std() > 1000
    if shot:
        assert abs(np.argmax(abs(np.fft.rfft(audio[:48000]))) - 700) < 3
    else:
        with ZipFile(target / "clips.zip") as archive:
            data = json.loads(archive.read("manifest.json"))
            assert data["engine"] == volc.ENGINE and data["cuts"] == rev.cuts
            assert len(data["segments"]) == 3
            assert data["protected"] == protected
            assert [s["keep_original"] for s in data["segments"]] == [
                any(a <= frame < b for a, b in protected) for frame in [0, 36, 84]
            ]
