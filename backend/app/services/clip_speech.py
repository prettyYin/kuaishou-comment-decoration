"""Distinguish foreground narration from background vocals without changing the source clock."""
from __future__ import annotations

import logging
import os
import sys
from contextlib import nullcontext
from pathlib import Path

import numpy as np

from app.services import clip_voice
from app.services.clip_engine import _run, _tool
from app.services.clip_groups import PRODUCT

LOG = logging.getLogger(__name__)
VERSION = "yamnet-v1"
STEP_MS = 480
STEP = clip_voice.RATE * STEP_MS // 1000
# 96 mel frames (960 ms) with 25 ms analysis windows and 10 ms stride.
INPUT_SIZE = 15600
# AudioSet indices in the official MediaPipe YAMNet float32/1 model.
SPEECH = [0, 1, 2, 3, 5, 12]  # speech, conversation, narration, synthesis, whispering
SINGING = slice(24, 33)  # includes chant, rap and humming
MUSIC = 132


def _interpreter(path: Path):
    # The local Windows venv includes the MSVC runtime next to python.exe.
    with os.add_dll_directory(str(Path(sys.executable).parent)) if os.name == "nt" else nullcontext():
        from ai_edge_litert.interpreter import Interpreter
    model = Interpreter(model_path=str(path), num_threads=2)
    model.allocate_tensors()
    source, = model.get_input_details()
    output, = model.get_output_details()
    if tuple(source["shape"]) != (INPUT_SIZE,) or tuple(output["shape"]) != (1, 521):
        raise ValueError("本地声音分类模型格式不匹配")
    return model, source["index"], output["index"]


def _samples(path: Path) -> np.ndarray:
    raw = _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
                "-ar", str(clip_voice.RATE), "-ac", "1", "-f", "f32le", "-"])
    if not raw:
        raise ValueError("没有可分类的音频")
    return np.clip(np.frombuffer(raw, "<f4"), -1, 1)


def _events(interpreter, samples: np.ndarray) -> np.ndarray:
    """Center each overlapping patch on its 480 ms reporting interval."""
    model, source, output = interpreter
    padded = np.pad(samples, (STEP // 2, INPUT_SIZE))
    scores = []
    for start in range(0, len(samples), STEP):
        model.set_tensor(source, padded[start:start + INPUT_SIZE])
        model.invoke()
        y = model.get_tensor(output)[0]
        scores.append((y[SPEECH].max(), y[SINGING].max(), y[MUSIC]))
    return np.asarray(scores)


def _mean(scores, start_ms, end_ms):
    first = start_ms // STEP_MS
    block = scores[first:(end_ms + STEP_MS - 1) // STEP_MS]
    if not len(block):
        return scores[-1]
    starts = (first + np.arange(len(block))) * STEP_MS
    weights = np.minimum(end_ms, starts + STEP_MS) - np.maximum(start_ms, starts)
    return np.average(block, weights=weights, axis=0)


def _decision(mix, vocals, matched: bool) -> bool | None:
    """None means that speech in a musical passage needs a speaker continuity check."""
    speech = max(mix[0], vocals[0])
    song = max(mix[1], vocals[1])
    music = mix[2]
    if song < .07 and music < .55:
        return True  # Keep ordinary ASR, including quiet speech with no subtitles.
    if speech < .30 or song >= speech:
        return False
    # A short opening can be the first voice in a clip. Require corroborating
    # evidence from the mix or a very clear stem before consulting neighbors.
    if song < .07 and (mix[0] >= .30 or (music < .80 and speech >= .60 and mix[0] >= .20)
                       or (music < .80 and speech >= .72)):
        return True
    if matched and speech >= .45 and song < .25:
        return True
    return None


def _same_speaker(samples, models, neighbors):
    if not neighbors:
        return {}
    try:
        return clip_voice._score(samples, models / clip_voice.CAM, sorted(neighbors))
    except (ImportError, OSError, RuntimeError, ValueError):
        LOG.warning("无法复核口播声纹，隐藏未核实的混音语句", exc_info=True)
        return {}


def classify(lines: list[dict], mix: np.ndarray, vocals: np.ndarray, compare) -> list[dict]:
    """Annotate the full array so that all edit indices and OCR evidence survive."""
    decisions = []
    for line in lines:
        if line["origin"] in ("confirmed", "screen"):
            decisions.append(line["origin"] == "confirmed")
            continue
        a, b = line["start_ms"], line["end_ms"]
        decisions.append(_decision(_mean(mix, a, b), _mean(vocals, a, b), line["origin"] == "matched"))

    # Only bridge to independently accepted narration, never through a run of
    # uncertain lines. A change of speaker alone cannot reject a clear voice.
    checks = {}
    for i, accepted in enumerate(decisions):
        if accepted is not None:
            continue
        for left, right in ((i - 1, i), (i, i + 1)):
            if left < 0 or right >= len(lines) or not (decisions[left] or decisions[right]):
                continue
            a, b = lines[left]["end_ms"], lines[right]["start_ms"]
            if 0 <= b - a <= 450:
                checks.setdefault(i, []).append((a + b) / 2000)
    scores = compare({p for points in checks.values() for p in points}) if checks else {}
    for i, points in checks.items():
        # Only the machine transcription may add evidence, never a user's rewrite.
        threshold = .56 if PRODUCT.search(lines[i]["text"]) else .62
        decisions[i] = any(scores.get(p, 0) >= threshold for p in points)
    return [{**line, "is_speech": bool(accepted)} for line, accepted in zip(lines, decisions)]


def review(work: Path, folder: Path, result: dict) -> dict:
    """Return a new result. The caller retains the original if inference fails."""
    lines = result["lines"]
    if any(line["origin"] in ("audio", "matched") for line in lines):
        models = Path(os.environ.get("CLIP_VOICE_MODELS", clip_voice.DEFAULT_MODELS))
        interpreter = _interpreter(models / "yamnet.tflite")
        samples = _samples(work / "preview.mp4")
        mix = _events(interpreter, samples)
        if result["separated"]:
            samples = _samples(folder / "vocals.m4a")
            vocals = _events(interpreter, samples)
        else:
            vocals = mix
        marked = classify(lines, mix, vocals, lambda points: _same_speaker(samples, models, points))
    else:
        marked = [{**line, "is_speech": line["origin"] == "confirmed"} for line in lines]
    return {**result, "lines": marked, "speech_filter": VERSION}
