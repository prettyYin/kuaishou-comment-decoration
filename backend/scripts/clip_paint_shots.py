"""Dedicated local GPU process. Receives only local frame ranges and masks, never cloud keys."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import torch

from scripts.clip_propainter_trial import composite, load_models, restore


def bands(lanes, w, h):
    # Separate distant captions and title cards so the face in between is never resampled.
    areas = sorted((int(y*h), round(b*h)) for row in lanes for _, y, _, b in row)
    groups = []
    for a, b in areas:
        if groups and a <= groups[-1][1] + h*.03:
            groups[-1][1] = max(b, groups[-1][1])
        else:
            groups.append([a, b])
    for a, b in groups:
        size = min(h, max(round(.42*w), b-a+round(w*.2)))
        y = max(0, min(h-size, (a+b-size)//2))
        yield a, b, y, size


def paint(frames, lanes, models, cfg):
    n, h, w = frames.shape[:3]
    for lo, hi, top, size in bands(lanes, w, h):
        masks = np.zeros((n, size, w), dtype=np.uint8)
        for i, row in enumerate(lanes):
            for x, y, r, b in row:
                if lo <= int(y*h) <= hi:
                    masks[i, int(y*h)-top:round(b*h)-top, int(x*w):round(r*w)] = 255
        band = frames[:, top:top+size]
        # Pad very short physical shots only inside the network. Never use a neighbouring shot.
        more = max(0, 6-n)
        if more:
            band = np.concatenate([band, np.repeat(band[-1:], more, axis=0)])
            masks = np.concatenate([masks, np.repeat(masks[-1:], more, axis=0)])
        prediction = restore(band, masks, models, cfg, {})
        for frame, pred, mask in zip(frames, prediction, masks):
            alpha = cv2.GaussianBlur(mask, (9, 9), 1.5).astype(np.float32) / 255
            alpha[round(.92*h)-top:] = 0
            composite(frame, top, pred, alpha)


def process(job, models, cfg):
    first, end = job["start"], job["end"]
    lanes = job["lanes"]
    if len(lanes) != end-first or not any(lanes):
        raise ValueError("Missing shot masks")
    cap = cv2.VideoCapture(job["source"])
    enc = None
    try:
        w, h = (int(cap.get(k)) for k in (3, 4))
        if not cap.set(cv2.CAP_PROP_POS_FRAMES, first):
            raise ValueError("Seek failed")
        command = [job["ffmpeg"], "-loglevel", "error", "-nostdin", "-f", "rawvideo",
                   "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-framerate", job["fps"], "-i", "pipe:0",
                   "-an", "-c:v", "libx264", "-threads", "3", "-preset", "veryfast",
                   "-crf", "16", "-bf", "0", "-pix_fmt", "yuv420p"]
        if job.get("bt709"):
            command += ["-vf", "scale=out_color_matrix=bt709", "-colorspace", "bt709",
                        "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
        enc = subprocess.Popen([*command, "-movflags", "+faststart", job["out"]], stdin=subprocess.PIPE)
        for base in range(0, len(lanes), 120):
            rows = lanes[base:base+120]
            frames = np.empty((len(rows), h, w, 3), dtype=np.uint8)
            for image in frames:
                ok, frame = cap.read()
                if not ok:
                    raise ValueError("Incomplete source")
                image[:] = frame
            if any(rows):
                paint(frames, rows, models, cfg)
            for image in frames:
                enc.stdin.write(image)
        enc.stdin.close()
        if enc.wait():
            raise ValueError("Encoding failed")
    finally:
        cap.release()
        if enc and enc.poll() is None:
            enc.kill()
            enc.wait()


if __name__ == "__main__":
    cv2.setNumThreads(2)
    config = SimpleNamespace(repo=Path(sys.argv[1]), device="cuda", width=576, batch=3, iters=12, radius=3)
    # Reserve stdout for replies, including in the presence of model progress messages.
    reply, sys.stdout = sys.stdout, sys.stderr
    networks = load_models(config)
    for line in sys.stdin:
        try:
            with torch.inference_mode():
                process(json.loads(line), networks, config)
            print("ok", file=reply, flush=True)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            torch.cuda.empty_cache()
            print(type(exc).__name__, file=reply, flush=True)
