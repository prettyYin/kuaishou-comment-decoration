"""Offline stems, timed speech and on-screen copy on the immutable source clock."""
from __future__ import annotations

import json
import logging
import os
import re
import wave
from collections import Counter
from contextlib import ExitStack
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from pypinyin import lazy_pinyin

from app.config import BACKEND_DIR
from app.services import clip_speech, clip_voice
from app.services.clip_engine import ClipEngineError, _run, _tool

LOG = logging.getLogger(__name__)
ENGINE = "script-v1"
TRACKS = ("vocals", "music")
SAMPLE_RATE = 44100


def _separator(models: Path):
    import sherpa_onnx as sherpa

    folder = models / "sherpa-onnx-spleeter-2stems-fp16"
    paths = [folder / f"{name}.fp16.onnx" for name in ("vocals", "accompaniment")]
    if not all(p.is_file() for p in paths):
        return None
    spleeter = sherpa.OfflineSourceSeparationSpleeterModelConfig(
        vocals=str(paths[0]), accompaniment=str(paths[1]))
    model = sherpa.OfflineSourceSeparationModelConfig(spleeter=spleeter, num_threads=2)
    return sherpa.OfflineSourceSeparation(sherpa.OfflineSourceSeparationConfig(model=model))


def _ffmpeg(source: Path, *args: str) -> None:
    _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(source), "-map", "0:a:0", *args])


def _separate(preview: Path, tmp: Path, separator) -> None:
    """Discard the model's edge padding so every input sample keeps its time."""
    mix = tmp / "mix.wav"
    _ffmpeg(preview, "-ar", str(SAMPLE_RATE), "-ac", "2", "-c:a", "pcm_s16le", str(mix))
    with wave.open(str(mix)) as src, ExitStack() as stack:
        tracks = [stack.enter_context(wave.open(str(tmp / f"{key}.wav"), "wb")) for key in TRACKS]
        for track in tracks:
            track.setparams(src.getparams())
        pad, step = SAMPLE_RATE, SAMPLE_RATE * 20
        for start in range(0, src.getnframes(), step):
            count = min(step, src.getnframes() - start)
            lo = max(0, start - pad)
            src.setpos(lo)
            data = np.frombuffer(src.readframes(count + start - lo + pad), "<i2").reshape(-1, 2)
            samples = np.zeros((2, count + 2 * pad), np.float32)
            offset = pad - (start - lo)
            samples[:, offset:offset + len(data)] = data.T.astype(np.float32) / 32768
            result = separator.process(SAMPLE_RATE, samples)
            if len(result.stems) != 2 or result.sample_rate != SAMPLE_RATE:
                raise ValueError("分轨采样率或声道数异常")
            for track, stem in zip(tracks, result.stems):
                chunk = np.asarray(stem.data, dtype=np.float32)[:, pad:pad + count]
                if chunk.shape != (2, count) or not np.isfinite(chunk).all():
                    raise ValueError("分轨与原声时长不一致")
                track.writeframes(np.clip(chunk.T * 32768, -32768, 32767).astype("<i2").tobytes())
    for key in TRACKS:
        _ffmpeg(tmp / f"{key}.wav", "-c:a", "aac", "-b:a", "160k", str(tmp / f"{key}.m4a"))


def audio(work: Path, progress) -> dict:
    folder = work / ENGINE
    folder.mkdir(exist_ok=True)
    cache = folder / "speech.json"
    if cache.is_file():
        data = json.loads(cache.read_bytes())
        if data["separated"] and all((folder / f"{key}.m4a").is_file() for key in TRACKS):
            return data

    models = Path(os.environ.get("CLIP_VOICE_MODELS", clip_voice.DEFAULT_MODELS))
    if not (models / "silero_vad.onnx").is_file():
        raise ValueError("缺少本地人声检测模型")
    with TemporaryDirectory(dir=folder) as name:
        tmp = Path(name)
        preview = work / "preview.mp4"
        separated = False
        try:
            separator = _separator(models)
            if separator is not None:
                _separate(preview, tmp, separator)
                separated = True
        except (ImportError, OSError, RuntimeError, ValueError):
            LOG.warning("分轨失败，使用原声识别", exc_info=True)
        progress(30)
        mono = tmp / "speech.wav"
        _ffmpeg(tmp / "vocals.wav" if separated else preview, "-ar", str(clip_voice.RATE),
                "-ac", "1", "-c:a", "pcm_s16le", str(mono))
        with wave.open(str(mono)) as wav:
            samples = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").astype(np.float32) / 32768
        speech = clip_voice._speech(samples, models)
        lines = clip_voice._transcript(mono, original=preview) if speech else []
        data = dict(separated=separated, speech=speech, lines=lines)
        if separated:
            for key in TRACKS:
                (tmp / f"{key}.m4a").replace(folder / f"{key}.m4a")
        (tmp / "speech.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (tmp / "speech.json").replace(cache)
        return data


def _recover_stretched(work: Path, raw: dict) -> dict:
    """Retry sparse, unusually long speech cues in isolation before matching captions."""
    lines = []
    for start, end, text in raw["lines"]:
        duration = end - start
        if duration >= 8 and len(text) < duration * 2.5:
            voiced = sum(max(0, min(end, b) - max(start, a)) for a, b in raw["speech"])
            if voiced >= duration * .6:
                track = work / ENGINE / "vocals.m4a" if raw["separated"] else work / "preview.mp4"
                try:
                    with TemporaryDirectory(dir=work) as tmp:
                        path = Path(tmp) / "excerpt.wav"
                        _ffmpeg(track, "-ss", str(start), "-t", str(duration), "-ar", str(clip_voice.RATE),
                                "-ac", "1", "-c:a", "pcm_s16le", str(path))
                        retry = clip_voice._transcript(path)
                    # Keep the original if the excerpt does not corroborate its opening.
                    words = "".join(line for _, _, line in retry)
                    if (len(retry) > 1 and len(words) > 1.5 * len(text)
                            and _ratio(lazy_pinyin(text), lazy_pinyin(words[:len(text)])) >= .65
                            and retry[-1][1] >= duration * .85):
                        lines.extend((start + a, min(end, start + b), line) for a, b, line in retry if a < duration)
                        continue
                except (OSError, ValueError, ClipEngineError):
                    LOG.warning("长句复核失败，保留首次转写", exc_info=True)
        lines.append((start, end, text))
    return {**raw, "lines": lines}


def screen(work: Path) -> list[dict] | None:
    folder = work / ENGINE
    folder.mkdir(exist_ok=True)
    path = folder / "screen.json"
    if not path.is_file():
        python = Path(os.environ.get("CLIP_OCR_PYTHON", "E:/Environment/ocr-venv/Scripts/python.exe"))
        if not python.is_file():
            return None
        with TemporaryDirectory(dir=folder) as name:
            tmp = Path(name) / "screen.json"
            _run([str(python), "-I", str(BACKEND_DIR / "scripts" / "clip_screen_text.py"),
                  str(work), str(tmp)], timeout=3600)
            tmp.replace(path)
    return json.loads(path.read_bytes())


def _ratio(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _captions(detections):
    """Consolidate noisy repeat OCR on the same baseline into one timed caption."""
    runs = []
    for row in detections:
        text = row["text"].strip()
        x, y, r, _ = row["box"]
        if (not re.search(r"[\u3400-\u9fff]", text) or len(text) < 2 or text.startswith("@")
                or r - x < .1 or not .16 <= (x + r) / 2 <= .84):
            continue
        for run in reversed(runs):
            if run["end_ms"] < row["start_ms"] - 500 or run["end_ms"] > row["start_ms"]:
                continue
            if abs(run["y"] - y) < .035 and _ratio(run["text"], text) >= .76:
                run["end_ms"] = row["end_ms"]
                run["variants"][text] += row["confidence"]
                run["text"] = run["variants"].most_common(1)[0][0]
                run["confidence"] = max(run["confidence"], row["confidence"])
                break
        else:
            runs.append(dict(start_ms=row["start_ms"], end_ms=row["end_ms"], text=text,
                             confidence=row["confidence"], y=y, variants=Counter({text: row["confidence"]})))
    # Exclude recurring watermarks and long-lived headings from the script.
    visible = Counter()
    for row in runs:
        visible[row["text"]] += row["end_ms"] - row["start_ms"]
    return sorted((row for row in runs if visible[row["text"]] < 9000 and row["confidence"] >= .84),
                  key=lambda row: (row["start_ms"], row["y"]))


def _spoken(raw, duration_ms):
    lines = []
    for a, b, text in raw["lines"]:
        text = text.strip()
        start, end = max(0, round(a * 1000)), min(duration_ms, round(b * 1000))
        if not text or end <= start or re.search(r"(.{1,8})\1{4,}", text):
            continue
        voiced = sum(max(0, min(b, r) - max(a, l)) for l, r in raw["speech"])
        if voiced < .2 * (b - a):
            continue
        lines.append(dict(start_ms=start, end_ms=end, text=text, origin="audio"))
    return lines


def _align(spoken, captions):
    """Use the audio clock. Accept written wording only when both timing and pronunciation match."""
    @lru_cache(maxsize=1024)
    def sounds(text):
        return lazy_pinyin(re.sub(r"[^\w]", "", text))

    # A top-corner label can coexist with captions. Don't concatenate the two.
    subtitles = [c for c in captions if not any(
        r["y"] > max(.5, c["y"] + .14) and r["start_ms"] < c["end_ms"] and c["start_ms"] < r["end_ms"]
        for r in captions)]
    i = 0
    while i < len(spoken):
        first = spoken[i]
        start = first["start_ms"]
        best = None
        # ASR may temporarily drift during a fast read. Look for the next
        # aligned end in a continuous run, preferring the shortest close match.
        for j in range(i, min(i + 18, len(spoken))):
            end = spoken[j]["end_ms"]
            if j > i and (end - start > 30000 or spoken[j]["start_ms"] - spoken[j - 1]["end_ms"] > 450):
                break
            if best and j > best[1] + 2:
                break
            cues = [c for c in subtitles if start <= (c["start_ms"] + c["end_ms"]) / 2 < end]
            if not cues or abs(cues[0]["start_ms"] - start) > 520 or abs(cues[-1]["end_ms"] - end) > 520:
                continue
            if any(c["start_ms"] - prev["end_ms"] > 750 for prev, c in zip(cues, cues[1:])):
                continue
            if any(c["confidence"] < .92 and c["end_ms"] - c["start_ms"] < 1000 for c in cues):
                continue
            original = "".join(m["text"] for m in spoken[i:j + 1])
            written = "".join(c["text"] for c in cues)
            if re.findall(r"\d+", written) != re.findall(r"\d+", original) and not (
                    len(cues) == 1 and cues[0]["confidence"] >= .96 and "号" in written):
                continue
            match = _ratio(sounds(original), sounds(written))
            if match < .59 or not .72 * len(original) <= len(written) <= 1.3 * len(original):
                continue
            score = match - .055 * (j - i)
            if not best or score > best[0]:
                best = (score, j, cues)
        if best:
            _, j, cues = best
            # Keep the outer speech times and use caption changes within a
            # matched run. Two simultaneous lines form one sentence.
            chunks = []
            for c in cues:
                if chunks and c["start_ms"] < chunks[-1]["end_ms"]:
                    chunks[-1]["text"] += c["text"]
                    chunks[-1]["end_ms"] = max(chunks[-1]["end_ms"], c["end_ms"])
                else:
                    chunks.append(dict(start_ms=c["start_ms"], end_ms=c["end_ms"],
                                       text=c["text"], origin="matched"))
            chunks[0]["start_ms"] = start
            chunks[-1]["end_ms"] = spoken[j]["end_ms"]
            yield from chunks
            i = j + 1
        else:
            yield first
            i += 1


def compose(raw: dict, detections: list[dict], times: list[float], confirmed: dict):
    """Use single source intervals. A sentence crossing a cut is stored only once."""
    captions = _captions(detections)
    spoken = list(_align(_spoken(raw, round(times[-1])), captions))
    for key, text in confirmed.items():
        if not isinstance(text, str) or not text.strip() or not re.fullmatch(r"\d+-\d+", key):
            continue
        left, right = map(int, key.split("-"))
        if not 0 <= left < right < len(times):
            continue
        a, b = round(times[left]), round(times[right])
        kept = []
        for row in spoken:
            if a <= (row["start_ms"] + row["end_ms"]) / 2 < b:
                continue
            if row["start_ms"] < a < row["end_ms"]:
                row["end_ms"] = a
            if row["start_ms"] < b < row["end_ms"]:
                row["start_ms"] = b
            kept.append(row)
        spoken = [*kept, dict(start_ms=a, end_ms=b, text=text.strip(), origin="confirmed")]
    # Treat unvoiced copy separately. Never add screen-only words to spoken text.
    for cue in captions:
        a, b = cue["start_ms"], cue["end_ms"]
        if any(row["start_ms"] < b - 150 and row["end_ms"] > a + 150 for row in spoken
               if row["origin"] != "screen"):
            continue
        if b - a < 500 or cue["confidence"] < .91:
            continue
        spoken.append(dict(start_ms=a, end_ms=b, text=cue["text"], origin="screen"))
    return sorted(spoken, key=lambda row: row["start_ms"])


def _dictionary(path: Path | None) -> dict[str, str]:
    if path and path.is_file():
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return {k: v.strip() for k, v in data.items() if k and isinstance(v, str) and v.strip()}
        except (ValueError, OSError):
            LOG.warning("跳过损坏的本地文稿校对文件", exc_info=True)
    return {}


def analyze(work: Path, times: list[float], has_audio: bool, progress, terms: Path | None = None):
    raw = _recover_stretched(work, audio(work, progress)) if has_audio else dict(separated=False, speech=[], lines=[])
    progress(60)
    try:
        detections = screen(work)
    except (ClipEngineError, OSError, ValueError):
        if not has_audio:
            raise
        LOG.warning("画面识别不可用，保留语音识别结果", exc_info=True)
        detections = None
    if not has_audio and detections is None:
        raise ValueError("无音轨，请配置本地画面文字识别工具")
    progress(94)
    # Only explicit, product-scoped developer corrections affect future OCR.
    glossary = _dictionary(terms)
    if glossary and detections:
        pattern = re.compile("|".join(re.escape(k) for k in sorted(glossary, key=len, reverse=True)))
        for row in detections:
            row["text"] = pattern.sub(lambda m: glossary[m.group()], row["text"])
    lines = compose(raw, detections or [], times, _dictionary(work / "confirmed-lines.json"))
    result = dict(engine=ENGINE, revision=1, separated=raw["separated"], ocr=detections is not None, lines=lines)
    try:
        return clip_speech.review(work, work / ENGINE, result)
    except (ImportError, OSError, RuntimeError, ValueError):
        LOG.warning("声音分类失败，保留原稿，可用 clip_recheck_speech 重新复核", exc_info=True)
        return result
