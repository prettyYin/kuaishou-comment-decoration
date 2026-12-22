"""Generate and verify a 6-second hard-cut test card with a two-frame insert."""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import clip_engine

WIDTH, HEIGHT = 540, 960
FPS, RATE = 30, 48000
# Shot title, frame count, tone in Hz, background and accent as RGB hex.
SHOTS = [
    ("SHOT 01", 36, 440, "3137CB", "C8FF86"),
    ("SHOT 02", 48, 660, "B83C28", "FFD488"),
    ("INSERT", 2, 1320, "F2C237", "31281D"),
    ("SHOT 03", 94, 880, "006150", "9CF6DD"),
]
BOUNDARIES = np.cumsum([shot[1] for shot in SHOTS]).tolist()


def _color(rgb):
    return tuple(bytes.fromhex(rgb)[::-1])


def _label(card, text, y, scale, color, weight=2, x=None):
    font = cv2.FONT_HERSHEY_DUPLEX
    if x is None:
        size, _ = cv2.getTextSize(text, font, scale, weight)
        x = (WIDTH - size[0]) // 2
    cv2.putText(card, text, (x, y), font, scale, color, weight, cv2.LINE_AA)


def _motif(card, shot, frame, color):
    center = (WIDTH // 2, 442)
    if shot == 0:
        for angle in range(0, 180, 9):
            cv2.ellipse(card, center, (201, 85), angle + frame * 0.6, 0, 360,
                        color, 2, cv2.LINE_AA)
        cv2.circle(card, center, 28, color, -1, cv2.LINE_AA)
    elif shot == 2:
        for angle in (45, -45):
            cv2.line(card, (270 - 128, 442 - 3 * angle), (270 + 128, 442 + 3 * angle),
                     color, 58, cv2.LINE_AA)
    else:
        theta = np.linspace(0, 2 * math.pi, 360)
        unit = np.stack([np.cos(theta), np.sin(theta)], axis=-1)
        for ring in range(16):
            radius = 30 + 10 * ring
            lobes = 6 if shot == 1 else 3
            phase = 0.22 * ring + frame * 0.035
            offset = radius * (1 + 0.15 * np.cos(lobes * theta + phase))
            points = np.rint(center + unit * offset[:, None]).astype(np.int32)
            cv2.polylines(card, [points], True, color, 3, cv2.LINE_AA)


def _card(shot, frame):
    title, _, tone, background, accent = SHOTS[shot]
    card = np.full((HEIGHT, WIDTH, 3), _color(background), np.uint8)
    ink = _color("31281D" if shot == 2 else "FFFBEF")
    pop = _color(accent)
    for x in (52, 66, 80):
        cv2.line(card, (x, 67), (x + 9, 46), pop, 6, cv2.LINE_AA)
    _label(card, "CLIP LAB", 66, 0.8, ink, x=108)
    _label(card, "30 FPS", 66, 0.8, ink, x=393)
    cv2.line(card, (48, 97), (492, 97), ink, 1)
    _label(card, title, 198, 2.7, ink, 6)
    _motif(card, shot, frame, pop)
    _label(card, f"FRAME  {frame:03}", 757, 1.9, ink, 4)
    cv2.line(card, (48, 827), (492, 827), ink, 2)
    cv2.line(card, (48, 827), (48 + round(444 * (frame + 1) / 180), 827), pop, 10)
    for n in BOUNDARIES[:-1]:
        x = 48 + round(444 * n / 180)
        cv2.line(card, (x, 812), (x, 842), ink, 2)
    _label(card, f"{tone} Hz", 906, 0.9, ink, x=48)
    _label(card, f"{frame // FPS:02} s  {frame % FPS:02} f", 906, 0.9, ink, x=328)
    return card


def make_sample(output: Path):
    output = output.resolve()
    if output.exists():
        raise FileExistsError("目标文件已存在，请另选测试片文件名。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        work = Path(folder)
        audio, video = work / "tones.wav", work / "card.mp4"
        with wave.open(str(audio), "wb") as track:
            track.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            for _, count, tone, *_ in SHOTS:
                time = np.arange(count * RATE // FPS) / RATE
                signal = 6400 * np.sin(2 * np.pi * time * tone)
                track.writeframes(signal.astype("<i2").tobytes())
        cmd = [
            clip_engine._tool("ffmpeg"), "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", str(FPS), "-i", "pipe:0",
            "-i", str(audio), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(video),
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as process:
            frame = 0
            for shot, (_, count, *_) in enumerate(SHOTS):
                for _ in range(count):
                    process.stdin.write(_card(shot, frame).tobytes())
                    frame += 1
        if process.returncode:
            raise RuntimeError("FFmpeg 未能生成测试片。")
        info = clip_engine.analyze(video, work)
        if info["cuts"] != BOUNDARIES[:-1] or info["frame_count"] != 180 or not info["has_audio"]:
            raise RuntimeError(f"检测结果与测试片设计不符，实际结果为 {info}")
        with output.open("xb") as destination:
            destination.write(video.read_bytes())
        print(f"{output}   {info['frame_count']} frames   cuts {info['cuts']}   drop [84, 86)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", required=True, type=Path, help="Target .mp4 path")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".mp4":
        parser.error("Output must have the .mp4 extension")
    make_sample(args.output)
