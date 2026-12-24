"""Local speaker changes, speech activity, transcripts and central scene samples.

Only relative similarities leave the worker. The preview is on the source frame
clock (including leading audio delay). No full-frame OCR or speaker identity lookup.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from app.config import BACKEND_DIR
from app.services.clip_engine import ClipEngineError, _NO_WINDOW, _run, _tool

LOG = logging.getLogger(__name__)
RATE = 16000
WINDOW = 4
DEFAULT_MODELS = BACKEND_DIR / "data" / "clip-lab" / "models"
CAM = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
ERES = "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx"


def _speech(samples, models: Path) -> list[tuple[float, float]]:
    import sherpa_onnx as sherpa

    config = sherpa.VadModelConfig()
    config.silero_vad.model = str(models / "silero_vad.onnx")
    config.silero_vad.min_silence_duration = 0.25
    vad = sherpa.VoiceActivityDetector(config, buffer_size_in_seconds=60)
    intervals = []
    step = config.silero_vad.window_size
    for start in range(0, len(samples), step):
        vad.accept_waveform(samples[start:start + step])
        if start + step >= len(samples):
            vad.flush()
        while not vad.empty():
            part = vad.front
            intervals.append((part.start / RATE, (part.start + len(part.samples)) / RATE))
            vad.pop()
    return intervals


def _music_similarity(samples: np.ndarray, t: float) -> float:
    """Compare persistent spectral peaks in the mix. Silence contributes no evidence."""
    center, radius = round(t * RATE), round(1.5 * RATE)
    if center < radius or center + radius > len(samples):
        return 0.0

    def peaks(side):
        # Median over overlapping 128 ms windows suppresses transient syllables.
        # Local whitening discounts broadband loudness and recording EQ.
        windows = np.lib.stride_tricks.sliding_window_view(side, 2048)[::256]
        mag = np.abs(np.fft.rfft(windows * np.hanning(2048), axis=1))
        typical = np.median(mag, axis=0)
        baseline = np.convolve(typical, np.ones(15) / 15, mode="same")
        contrast = np.log((typical + 1e-6) / (baseline + 1e-6))
        band = np.maximum(0, contrast[8:500])
        if band.max() < 1 or typical[8:500].max() < .01:
            return np.zeros_like(band)
        return band / np.linalg.norm(band)

    left = peaks(samples[center - radius:center])
    right = peaks(samples[center:center + radius])
    return round(float(left @ right), 3)


def _score(samples, model: Path, points: list[float]) -> dict[float, float]:
    import sherpa_onnx as sherpa

    if not points:
        return {}
    extractor = sherpa.SpeakerEmbeddingExtractor(
        sherpa.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2)
    )

    def vector(start, stop):
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, samples[start:stop])
        stream.input_finished()
        embedding = np.asarray(extractor.compute(stream))
        return embedding / max(np.linalg.norm(embedding), 1e-8)

    scores = {}
    for point in points:
        n = round(point * RATE)
        left = vector(max(0, n - WINDOW * RATE), n)
        right = vector(n, n + WINDOW * RATE)
        scores[point] = round(float(np.clip(left @ right, -1, 1)), 3)
    return scores


def _transcript(audio: Path, *, original: Path | None = None, retry=True) -> list[tuple[float, float, str]]:
    root = Path(os.environ.get("CLIP_WHISPER_ROOT", "E:/Environment/whisper"))
    binary = root / "bin" / ("whisper-cli.exe" if os.name == "nt" else "whisper-cli")
    model = root / "models" / "ggml-base.bin"
    if not binary.is_file() or not model.is_file():
        raise ValueError("本地转写工具未就绪，请检查 CLIP_WHISPER_ROOT 与 ggml-base.bin")
    prefix = audio.with_suffix("")
    try:
        subprocess.run([
            str(binary), "-m", str(model), "-f", str(audio), "-l", "zh",
            "-ng", "-nf", "-t", "4", "-osrt", "-of", str(prefix),
        ], check=True, timeout=900, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("本地口播转写失败，请检查 Whisper 运行环境") from exc

    def seconds(stamp):
        h, m, s = stamp.replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    result = []
    # Whisper can truncate a multi-byte token at the end of one cue. Keep
    # independent cues on their source clock even if that interval needs a retry.
    srt = prefix.with_suffix(".srt").read_text(encoding="utf-8-sig", errors="replace")
    for block in re.split(r"\n\s*\n", srt.strip()):
        lines = block.splitlines()
        if len(lines) >= 3 and " --> " in lines[1]:
            start, end = map(seconds, lines[1].split(" --> "))
            text = "".join(lines[2:]).strip()
            repetitive = re.search(r"(.{1,8})\1{4,}", text)
            if "\ufffd" in text or repetitive:
                if retry and end > start:
                    try:
                        with TemporaryDirectory(dir=audio.parent) as temp:
                            excerpt = Path(temp) / "retry.wav"
                            _run([_tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(original or audio),
                                  "-ss", str(start), "-t", str(end-start), "-map", "0:a:0", "-ar", str(RATE),
                                  "-ac", "1", "-c:a", "pcm_s16le", str(excerpt)])
                            recovered = [(start + a, min(end, start + b), line)
                                         for a, b, line in _transcript(excerpt, retry=False)
                                         if 0 <= a < end - start and b > a]
                        if recovered:
                            result.extend(recovered)
                            continue
                    except (ClipEngineError, OSError, ValueError):
                        LOG.warning("异常口播区间重试失败，保留其他有效句子", exc_info=True)
                if repetitive:
                    continue
                text = text.replace("\ufffd", "").strip()
            if text:
                result.append((start, end, text))
    return result


def _scenes(preview: Path, bounds: list[int]) -> np.ndarray:
    # Select one frame per shot in presentation order. Exclude the title, lower
    # thirds and side margins. Small luma patches are scene cues, not face IDs.
    wanted = [(a + b - 1) // 2 for a, b in zip(bounds, bounds[1:])]
    select = "+".join(f"eq(n\\,{n})" for n in wanted)
    filters = f"select={select},crop=iw*0.76:ih*0.40:iw*0.12:ih*0.18,scale=16:16:flags=area"
    with TemporaryDirectory() as temp:
        script = Path(temp) / "scenes.txt"
        script.write_text(filters, encoding="ascii")
        data = _run([
            _tool("ffmpeg"), "-v", "error", "-nostdin", "-threads", "2", "-i", str(preview),
            "-an", "-/filter:v", str(script), "-fps_mode", "passthrough",
            "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
        ])
    if len(data) != len(wanted) * 256:
        raise ValueError("预览帧与镜头索引不一致，无法核对场景")
    return np.frombuffer(data, dtype=np.uint8).reshape(-1, 16, 16).astype(np.float32)


def extract(preview: Path, bounds: list[int], times: list[float], progress):
    """times are in seconds, one per shot boundary including both endpoints."""
    models = Path(os.environ.get("CLIP_VOICE_MODELS", DEFAULT_MODELS))
    if not all((models / name).is_file() for name in (CAM, ERES, "silero_vad.onnx")):
        raise ValueError("缺少声纹或人声模型，请检查 CLIP_VOICE_MODELS 模型目录")
    with TemporaryDirectory(prefix="clip-speech-") as temp:
        audio = Path(temp) / "audio.wav"
        _run([
            _tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(preview),
            "-map", "0:a:0", "-ar", str(RATE), "-ac", "1", "-c:a", "pcm_s16le", str(audio),
        ])
        with wave.open(str(audio)) as wav:
            samples = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").astype(np.float32) / 32768
        speech = _speech(samples, models)
        progress(20)
        if sum(b - a for a, b in speech) < 4:
            return None
        points = [t for t in times[1:-1] if 1.5 <= t <= len(samples) / RATE - 1.5]
        primary = _score(samples, models / CAM, points)
        progress(40)
        # The second, slower model only runs on plausible speaker transitions.
        secondary = _score(samples, models / ERES, [t for t in points if primary[t] < 0.62])
        progress(55)
        transcript = _transcript(audio)
        progress(85)
    scenes = _scenes(preview, bounds)
    progress(95)
    music = {t: _music_similarity(samples, t) for t in points}
    return speech, primary, secondary, transcript, scenes, music
