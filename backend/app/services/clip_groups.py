"""Deterministic candidate groups over physical shots. No names or IDs as inputs."""
from __future__ import annotations

import re
from pathlib import Path
from statistics import median

import numpy as np

from app.services import clip_voice

ENGINE = "local-speech-v1"
MIN_SECONDS = 8
PRODUCT = re.compile(r"遮瑕|黑眼圈|遮暇|色号|防水|刷头|粉底|卡粉|底[装妆]|上[装妆]|膚色|肤色")
PERSONAL = re.compile(r"大家好|我是|我[这這]边|跟大家|给大家|我第一次|我平时|我就会|跟着我|我自己|我最近|我一直|我用的|给你们|自从有了")
PITCH = re.compile(r"分享|推荐|试一?试|用这个|用它|要买|好用|试一下|可以去用|安利|可以用|快去|入手|自从有了")


def _similar(a, b) -> float:
    x, y = a.ravel() - a.mean(), b.ravel() - b.mean()
    return float((x @ y) / max(np.linalg.norm(x) * np.linalg.norm(y), 1e-6))


def _signature(scenes) -> str:
    # Compact horizontal gradient hashes from the cropped shot midpoints.
    bits = scenes[:, ::2, 1::2] > scenes[:, ::2, ::2]
    return np.packbits(bits).tobytes().hex()


def reused(a: dict, b: dict) -> bool:
    """Only flag full sequences with matching rhythm AND similar image content."""
    if (len(a["lengths"]) < 4 or a["lengths"] != b["lengths"]
            or abs(a["duration_ms"] - b["duration_ms"]) > 100 or not a["signature"]):
        return False
    diff = int(a["signature"], 16) ^ int(b["signature"], 16)
    return diff.bit_count() <= len(a["signature"]) * 4 * 0.12


def _breaks(times, primary, secondary, transcript):
    # Nearby cuts share much of the same four-second context. Keep the
    # strongest joint discontinuity, preserving short intervening speakers.
    options = [i for i, t in enumerate(times[1:-1], 1)
               if primary.get(t, 1) < 0.56 and secondary.get(t, 1) < 0.56]
    kept = []
    for i in sorted(options, key=lambda j: primary[times[j]] + secondary[times[j]]):
        # A change can depress multiple scores either side of a short shot.
        # Keep separate intro stings, but avoid clipping a spoken closing line.
        t = times[i]
        mid_sentence = any(l + 0.35 < t < r - 0.35 for l, r, _ in transcript)
        if all(abs(t - times[other]) >= (3 if mid_sentence else 2) for other in kept):
            kept.append(i)
    return [0, *sorted(kept), len(times) - 1]


def group_shots(bounds, times, speech, primary, secondary, transcript, scenes):
    """Use half-open spans throughout. ASR belongs to the span containing its midpoint."""
    groups = []
    changes = _breaks(times, primary, secondary, transcript)
    for i, j in zip(changes, changes[1:]):
        a, b = times[i], times[j]
        if b - a < MIN_SECONDS:
            continue
        spoken = sum(max(0, min(b, r) - max(a, l)) for l, r in speech)
        if spoken < 0.55 * (b - a):
            continue
        lines = [x for l, r, x in transcript if a <= (l + r) / 2 < b and x]
        text = "".join(lines).replace(" ", "")
        personal = bool(PERSONAL.search(text))
        pitch = bool(PITCH.search(text))
        similarities = [_similar(scenes[i], shot) for shot in scenes[i + 1:j]]
        departure = next((n for n, value in enumerate(similarities) if value < 0.5), None)
        returned = departure is not None and max(similarities[departure + 1:], default=0) >= 0.68
        # Plain promotional hooks can contain the same product and sales words
        # as endorsements. Require personal language, or an intervening speaker
        # with product pitch and a return to the opening setting.
        if not PRODUCT.search(text) or not (personal or (i and pitch and returned)):
            continue
        internal = [primary[t] for t in times[i + 1:j] if t in primary]
        cues = []
        if personal:
            cues.append("个人体验口播")
        if pitch:
            cues.append("分享或推荐用语")
        if returned:
            cues.append("回到相似场景")
        if internal and median(internal) >= 0.65:
            cues.append("跨镜音色连续")
        groups.append({
            "start_frame": bounds[i], "end_frame": bounds[j],
            "duration_ms": round((b - a) * 1000),
            "lengths": [y - x for x, y in zip(bounds[i:j], bounds[i + 1:j + 1])],
            "signature": _signature(scenes[i:j]),
            "speech_ratio": round(min(1.0, spoken / (b - a)), 3),
            "start_score": primary.get(a), "end_score": primary.get(b),
            "start_check": secondary.get(a), "end_check": secondary.get(b),
            "inner_score": round(median(internal), 3) if internal else None,
            "cues": cues, "opening": lines[0][:64], "closing": lines[-1][:64],
        })
    return groups


def analyze(preview: Path, cuts: list[int], frame_times: list[float], progress) -> dict:
    bounds = [0, *cuts, len(frame_times) - 1]
    times = [frame_times[n] / 1000 for n in bounds]
    features = clip_voice.extract(preview, bounds, times, progress)
    groups = group_shots(bounds, times, *features) if features else []
    return {"engine": ENGINE, "groups": groups, "speech": features is not None}
