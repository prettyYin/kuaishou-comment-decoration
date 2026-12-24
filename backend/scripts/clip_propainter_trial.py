"""Offline, single-shot ProPainter evaluation. No model runs in the web server.

Use a separate checkout of sczhou/ProPainter with its S-Lab license and weights.
The local crop is always decoded from the source. V1 and V2 provide comparison
frames, source timing and OCR boxes, never pixel inputs for inference.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

if __package__:
    from .clip_detail import fixed_mask
else:
    from clip_detail import fixed_mask

WEIGHTS = {
    "raft-things.pth": "fcfa4125d6418f4de95d84aec20a3c5f4e205101715a79f193243c186ac9a7e1",
    "recurrent_flow_completion.pth": "22939a1a7900da878dbe1ccd011d646b1bfb30b8290039d8ff0e0c2fefbfd283",
    "ProPainter.pth": "12c070c4b48f374c91d8a2a17851140b85c159621080989f9e191bbc18bd6591",
}


def windows(count, step, pad):
    """Read overlapping windows but keep every central frame exactly once."""
    for start in range(0, count, step):
        end = min(count, start + step)
        left, right = max(0, start - pad), min(count, end + pad)
        yield left, right, slice(start - left, end - left), slice(start, end)


def prepare(source, boxes, start, stop, top, height):
    capture = cv2.VideoCapture(str(source))
    try:
        w = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = capture.get(cv2.CAP_PROP_FPS)
        if top < 0 or min(w, height) < 128 or top + height > h or (top | w | height | h) % 2:
            raise ValueError("Expected an even, in-bounds, full-width band")
        lanes = [[box for box in line if top <= box[1]*h and box[3]*h <= top+height]
                 for line in boxes[start:stop]]
        if len(lanes) != stop-start or stop-start < 4:
            raise ValueError("Incomplete OCR timeline or shot too short")
        images = np.empty((stop-start, height, w, 3), np.uint8)
        if not capture.set(cv2.CAP_PROP_POS_FRAMES, start):
            raise ValueError("Cannot seek to the shot")
        for frame in images:
            ok, image = capture.read()
            if not ok:
                raise ValueError("Incomplete source")
            frame[:] = image[top:top+height]
        mask = fixed_mask(images, top, h, lanes)
        if mask is None:
            raise ValueError("No persistent text stencil in this crop")
        return images, mask, fps, h
    finally:
        capture.release()


def load_models(args):
    weights = args.repo / "weights"
    for filename, digest in WEIGHTS.items():
        with (weights / filename).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Unexpected model checkpoint: {filename}")
    sys.path.insert(0, str(args.repo.resolve()))
    import torch
    from model.modules.flow_comp_raft import RAFT_bi
    from model.recurrent_flow_completion import RecurrentFlowCompleteNet
    from model.propainter import InpaintGenerator

    torch.set_num_threads(5)
    if args.device == "cuda":
        print(torch.cuda.get_device_name(), torch.cuda.mem_get_info(), flush=True)
    raft = RAFT_bi(str(weights / "raft-things.pth"), args.device)
    completion = RecurrentFlowCompleteNet(str(weights / "recurrent_flow_completion.pth"))
    painter = InpaintGenerator(model_path=str(weights / "ProPainter.pth"))
    return raft.eval(), completion.eval().to(args.device), painter.eval().to(args.device)


def restore(images, mask, models, args, times):
    """Offload intermediate tensors to host RAM between the three GPU stages."""
    import torch

    device = args.device
    raft, completion, painter = models
    n, height, width = images.shape[:3]
    w, h = args.width, round(height*args.width/width/8)*8
    if w % 8 or min(w, h) < 128:
        raise ValueError("Network size must be divisible by eight and at least 128")
    data = np.stack([cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA) for frame in images])
    frames = torch.from_numpy(data[:, :, :, ::-1].copy()).permute(0, 3, 1, 2).contiguous()
    # The trial has one fixed stencil. Library captions can move within a shot.
    masks = mask[None] if mask.ndim == 2 else mask
    if len(masks) not in (1, n) or masks.shape[1:] != (height, width):
        raise ValueError("Mask timeline does not match the crop")
    stencil = np.stack([cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA) for m in masks]) > 0
    fill = torch.from_numpy(stencil).float().to(device)[None, :, None].expand(1, n, 1, h, w)
    halo = np.stack([cv2.dilate(m, np.ones((5, 5), np.uint8)) for m in stencil.astype(np.uint8)])
    flow_mask = torch.from_numpy(halo).float().to(device)[None, :, None].expand_as(fill)
    flows = [torch.empty(n-1, 2, h, w) for _ in range(2)]

    def tensor(a, b):
        return frames[a:b].to(device).float().div_(127.5).sub_(1)[None]

    def progress(stage, at, size):
        if at != size and at % 40 >= args.batch:
            return
        peak = torch.cuda.max_memory_allocated()//2**20 if device == "cuda" else 0
        print(stage, at, "/", size, round(perf_counter()-started, 2), "s", peak, "MiB", flush=True)

    started = perf_counter()
    for a in range(0, n-1, args.batch):
        b = min(a+args.batch, n-1)
        result = raft(tensor(a, b+1), iters=args.iters)
        for i in range(2):
            flows[i][a:b].copy_(result[i][0])
        del result
        progress("flow", b, n-1)
    times["raft"] = perf_counter()-started
    torch.cuda.empty_cache()

    def pair(a, b):
        return tuple(flow[None, a:b].to(device) for flow in flows)

    started = perf_counter()
    for a, b, inner, dest in windows(n-1, 8, 3):
        partial = pair(a, b)
        cover = flow_mask[:, a:b+1].contiguous()
        completed, _ = completion.forward_bidirect_flow(partial, cover)
        merged = completion.combine_flow(partial, completed, cover)
        for i in range(2):
            flows[i][dest].copy_(merged[i][0, inner])
        del partial, cover, completed, merged
    times["completion"] = perf_counter()-started
    progress("completion", n, n)
    torch.cuda.empty_cache()

    started = perf_counter()
    updated = torch.empty(n, 3, h, w)
    missing = torch.empty(n, 1, h, w)
    for a, b, inner, dest in windows(n, 40, 12):
        cover = fill[:, a:b].contiguous()
        known = tensor(a, b)*(1-cover)
        propagated, gaps = painter.img_propagation(known, pair(a, b-1), cover, "nearest")
        updated[dest].copy_(known[0, inner] + propagated[0, inner]*cover[0, inner])
        missing[dest].copy_(gaps.reshape(-1, 1, h, w)[inner])
        del propagated, gaps, known, cover
    times["propagation"] = perf_counter()-started
    progress("propagation", n, n)
    torch.cuda.empty_cache()

    started = perf_counter()
    averaged = np.zeros((n, h, w, 3), np.float32)
    weights = np.zeros(n, np.float32)
    radius = args.radius
    for center in range(0, n, radius):
        a, b = max(0, center-radius), min(n, center+radius+1)
        refs = [i for i in (center-40, center-15, center+15, center+40) if 0 <= i < n]
        indices = [*range(a, b), *refs]
        pred = painter(updated[indices][None].to(device), pair(a, b-1),
                       fill[:, indices].contiguous(),
                       missing[indices][None].to(device), b-a)
        result = pred[0].permute(0, 2, 3, 1).cpu().numpy()
        if not np.isfinite(result).all():
            raise ValueError("Non-finite ProPainter prediction")
        weight = 1.0 - np.abs(np.arange(a, b)-center)/(radius+1)
        averaged[a:b] += result*weight[:, None, None, None]
        weights[a:b] += weight
        del pred
        progress("paint", min(n, center+radius), n)
    times["transformer"] = perf_counter()-started
    if not np.all(weights > 0):
        raise ValueError("Missing frame prediction")
    averaged /= weights[:, None, None, None]
    averaged += 1
    averaged *= 127.5
    return np.clip(averaged, 0, 255, out=averaged).astype(np.uint8)[..., ::-1]


def composite(frame, top, prediction, alpha):
    height, width = alpha.shape
    patch = cv2.resize(prediction, (width, height), interpolation=cv2.INTER_CUBIC)
    band = frame[top:top+height]
    cv2.blendLinear(patch, band, alpha, 1-alpha, band)


def check_video(path, expected):
    capture = cv2.VideoCapture(str(path))
    try:
        actual = tuple(round(capture.get(key)) for key in (3, 4, 7))
        if actual != expected:
            raise ValueError(f"Incomplete {path.name}: {actual}")
    finally:
        capture.release()


def encode(args, files, first, fps, full_height, mask, predictions):
    """Keep the original outside the stencil. Both outputs use the same shot audio."""
    h, w = mask.shape
    alpha = cv2.min(mask, cv2.GaussianBlur(mask, (5, 5), .85)).astype(np.float32)/255.
    full = args.out / "shot.mp4"
    common = [args.ffmpeg, "-nostdin", "-n", "-v", "error"]
    codec = ["-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-crf", "14",
             "-pix_fmt", "yuv420p", "-bf", "0", "-g", "15", "-c:a", "copy", "-movflags", "+faststart"]
    command = [*common, "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{full_height}",
               "-r", str(fps), "-i", "pipe:0", "-i", files[1], "-map", "0:v:0", "-map", "1:a:0?",
               *codec, full]
    capture = cv2.VideoCapture(str(args.source))
    try:
        if not capture.set(cv2.CAP_PROP_POS_FRAMES, first):
            raise ValueError("Cannot seek for compositing")
        with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
            for pred in predictions:
                ok, frame = capture.read()
                if not ok:
                    raise ValueError("Incomplete source")
                composite(frame, args.top, pred, alpha)
                proc.stdin.write(frame)
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("Shot encode failed")
    finally:
        capture.release()
    check_video(full, (w, full_height, len(predictions)))
    if args.shot_only:
        return
    cmd = [*common]
    filters = []
    for i, path in enumerate([*files, full]):
        cmd += ["-threads", "2", "-i", path]
        filters.append(f"[{i}:v]setpts=PTS-STARTPTS,crop={w}:{h}:0:{args.top}[v{i}]")
    filters.append("[v0][v1][v2]vstack=inputs=3:shortest=1[out]")
    stack = args.out / "comparison.mp4"
    subprocess.run([*cmd, "-filter_complex", ";".join(filters), "-map", "[out]", "-map", "2:a:0?",
                    *codec, stack], check=True)
    check_video(stack, (w, 3*h, len(predictions)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "source", "v1", "v2", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--shot", type=int, required=True)
    parser.add_argument("--top", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--width", type=int, default=576)
    parser.add_argument("--iters", type=int, default=12)
    parser.add_argument("--batch", type=int, default=3)
    parser.add_argument("--radius", type=int, choices=(2, 3, 4, 5), default=3)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--shot-only", action="store_true",
                        help="Time the playable shot only, skipping the raw predictions and comparison reel")
    args = parser.parse_args()
    if args.iters <= 0 or args.batch <= 0:
        parser.error("--iters and --batch must be positive")
    clock = perf_counter()
    cv2.setNumThreads(2)
    times = {}
    original, latest = [json.loads((folder/"manifest.json").read_bytes()) for folder in (args.v1, args.v2)]
    if any(original[k] != latest[k] for k in ("source_id", "version", "cuts", "segments", "original_name")):
        raise ValueError("The clean versions belong to different shots")
    if (not original["engine"].startswith("migan-ocr-v1") or latest["engine"] != "temporal-migan-v2"
            or not 1 <= args.shot <= len(latest["segments"])):
        raise ValueError("Invalid comparison versions or shot")
    segment = latest["segments"][args.shot-1]
    first, end = segment["start_frame"], segment["end_frame"]
    name = f"clip_{args.shot:08d}.mp4"
    clips = [folder / "clips" / name for folder in (args.v1, args.v2)]
    if segment["file"] != name or not all(path.is_file() for path in clips):
        raise ValueError("Missing shot")
    args.out.mkdir(exist_ok=False, parents=True)
    boxes = json.loads((args.v2/"regions.json").read_bytes())["regions"]
    with args.source.open("rb") as stream:
        source_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    images, mask, fps, full_height = prepare(args.source, boxes, first, end, args.top, args.height)
    if (abs(fps-round(fps)) > 1e-5 or abs(first*1000/fps-segment["start_ms"]) > 1
            or abs(end*1000/fps-segment["end_ms"]) > 1):
        raise ValueError("This offline comparison requires aligned integer-rate sources")
    times["prepare"] = perf_counter()-clock
    print("prepare", images.shape, cv2.countNonZero(mask), times, flush=True)
    start = perf_counter()
    models = load_models(args)
    import torch
    times["load"] = perf_counter()-start
    start = perf_counter()
    with torch.inference_mode():
        predictions = restore(images, mask, models, args, times)
    times["inference"] = perf_counter()-start
    if not args.shot_only:
        np.save(args.out/"prediction.npy", predictions)
    cv2.imwrite(str(args.out/"mask.png"), mask)
    start = perf_counter()
    encode(args, clips, first, fps, full_height, mask, predictions)
    times["encode"] = perf_counter()-start
    times["total"] = perf_counter()-clock
    report = dict(source_id=latest["source_id"], source_sha256=source_sha256,
                  version=latest["version"], shot=args.shot,
                  start_frame=first, end_frame=end, fps=round(fps), top=args.top, height=args.height,
                  input_width=predictions.shape[2], input_height=predictions.shape[1], engine="propainter",
                  baseline=original["engine"], prior_dirs=[folder.name for folder in (args.v1, args.v2)],
                  radius=args.radius, iters=args.iters, batch=args.batch, shot_only=args.shot_only,
                  device=torch.cuda.get_device_name() if args.device == "cuda" else "CPU",
                  peak_mib=round(torch.cuda.max_memory_allocated()/2**20) if args.device == "cuda" else 0,
                  times={k: round(v, 3) for k, v in times.items()})
    print(report, flush=True)
    (args.out/"report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
