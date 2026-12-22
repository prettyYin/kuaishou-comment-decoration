"""Shot-local motion compensation for captions. Inputs are unmodified BGR frames."""
from __future__ import annotations

import cv2
import numpy as np


def infer(model, image, mask):
    result = model.run(None, {
        "image": np.ascontiguousarray(image.transpose(2, 0, 1)[None, ::-1]),
        "mask": cv2.bitwise_not(mask)[None, None],
    })[0]
    return result[0, ::-1].transpose(1, 2, 0)


def local_fill(image, holes, model):
    """Use the model only where no corresponding pixel was observed."""
    x, y, w, h = cv2.boundingRect(holes)
    if not w or not h:
        return image
    height, width = holes.shape
    cw = min(width, max(w + 60, 2*h, min(width, 320)))
    ch = min(height, max(h + 64, int(cw * .45)))
    l = min(width-cw, max(0, x - (cw-w)//2))
    t = min(height-ch, max(0, y - (ch-h)//2))
    patch = image[t:t+ch, l:l+cw]
    region = holes[t:t+ch, l:l+cw]
    # Expand before subsampling so a one-pixel hole cannot disappear.
    small = cv2.resize(cv2.dilate(region, np.ones((5, 5), np.uint8)), (256, 128), interpolation=cv2.INTER_AREA)
    mask = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY)[1]
    pred = infer(model, cv2.resize(patch, (256, 128), interpolation=cv2.INTER_AREA), mask)
    output = image.copy()
    cv2.copyTo(cv2.resize(pred, (cw, ch), interpolation=cv2.INTER_CUBIC), region, output[t:t+ch, l:l+cw])
    return output


def caption_mask(image, boxes, top, full_height):
    """Tighten outlined subtitles inside their OCR bounds. Keep opaque labels whole."""
    height, width = image.shape[:2]
    mask = np.zeros((height, width), np.uint8)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    rad = max(2, round(width / 145))
    kernel = np.ones((2*rad+1, 2*rad+1), np.uint8)
    halo = cv2.erode(gray, kernel)
    bright = cv2.inRange(gray, 156, 255)
    strokes = cv2.bitwise_and(bright, cv2.inRange(cv2.subtract(gray, halo), 78, 255))
    strokes = cv2.dilate(strokes, np.ones((4*rad+1, 4*rad+1), np.uint8))
    for left, start, right, end in boxes:
        x0, x1 = round(left*width), round(right*width)
        y0, y1 = max(0, round(start*full_height)-top), min(height, int(min(.92, end)*full_height)-top)
        if x0 >= x1 or y0 >= y1:
            continue
        roi = mask[y0:y1, x0:x1]
        active = strokes[y0:y1, x0:x1]
        # Only narrow high-contrast, centred dialogue. Animated banners, very
        # small badges, and text on coloured bars need their backgrounds removed.
        if (.60 < start and end < .845 and left < .48 < right and end-start < .061
                and cv2.countNonZero(active) > .30*active.size):
            cv2.bitwise_or(roi, active, roi)
        else:
            roi[:] = 255
    return mask


def move(src, ref, points, forbidden):
    """Estimate a small similarity motion from observed (non-letter) landmarks."""
    if points is None or len(points) < 5:
        return None
    dest, ok, error = cv2.calcOpticalFlowPyrLK(src, ref, points, None, winSize=(17, 17), maxLevel=3)
    h, w = src.shape
    x, y = np.rint(dest[:, 0]).astype(int).T
    valid = ((ok[:, 0] > 0) & (error[:, 0] < 22) & (x >= 0) & (x < w) & (y >= 0) & (y < h))
    valid &= forbidden[y.clip(0, h-1), x.clip(0, w-1)] == 0
    if valid.sum() < 5:
        return None
    transform, inliers = cv2.estimateAffinePartial2D(
        points[valid], dest[valid], ransacReprojThreshold=2.5, maxIters=300,
    )
    if (transform is None or inliers.sum() < max(5, valid.sum()*.35)
            or not .87 < np.linalg.norm(transform[:, 0]) < 1.15):
        return None
    return transform


def borrow(dst, mask, refs):
    """Project visible reference pixels only. Reject disagreement around occlusions."""
    h, w = mask.shape
    best = np.full((h, w), 24., np.float32)
    combined = dst.copy()
    known = np.zeros_like(mask)
    for ref, blocked, affine in refs:
        if affine is None:
            continue
        def warp(mat, border=0):
            return cv2.warpAffine(mat, affine, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                  borderValue=border)
        candidate = warp(ref)
        visible = warp(blocked, 255) == 0
        shared = (visible & (mask == 0)).astype(np.float32)
        delta = cv2.cvtColor(cv2.absdiff(candidate, dst), cv2.COLOR_BGR2GRAY)
        k = max(31, min(h, int(w*.17))) | 1
        count = cv2.boxFilter(shared, -1, (k, k))
        cost = (cv2.boxFilter(delta*shared, -1, (k, k)) + 1.2) / (count + .001)
        win = (mask > 0) & visible & (cost < best)
        best[win] = cost[win]
        cv2.copyTo(candidate, win.astype(np.uint8), combined)
        known[win] = 255
    # Discard isolated one-pixel matches and leave them to the local model.
    known = cv2.morphologyEx(known, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return combined, cv2.subtract(mask, known)


def normal_band(frames, boxes, top, bottom, model, stats):
    h, w = frames[0].shape[:2]
    # Keep original pixels for compositing, estimate motion at half resolution.
    size = (max(16, w//2), max(16, (bottom-top)//2))
    scale = size[0]/w
    images = [cv2.resize(f[top:bottom], size, interpolation=cv2.INTER_AREA) for f in frames]
    masks = [caption_mask(im, b, round(top*scale), round(h*scale)) for im, b in zip(images, boxes)]
    gray = [cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) for img in images]
    forbidden = [cv2.dilate(m, np.ones((11, 11), np.uint8)) for m in masks]
    for i, (im, mask) in enumerate(zip(images, masks)):
        if not cv2.countNonZero(mask):
            continue
        pts = cv2.goodFeaturesToTrack(gray[i], 110, .012, 8, mask=cv2.bitwise_not(forbidden[i]))
        # Use near neighbours for moving subjects and more distant frames
        # to find pixels exposed by a caption change or camera movement.
        n = len(frames)
        choices = {max(0, i-6), min(n-1, i+6), max(0, i-23), min(n-1, i+23)} - {i}
        refs = [(images[j], forbidden[j], move(gray[i], gray[j], pts, forbidden[j]))
                for j in sorted(choices)]
        combined, missing = borrow(im, mask, refs)
        stats["borrowed_pixels"] += cv2.countNonZero(mask)-cv2.countNonZero(missing)
        stats["model_pixels"] += cv2.countNonZero(missing)
        filled = local_fill(combined, missing, model)
        # Feather inside the mask, leaving the legal strip and source outside it untouched.
        weight = cv2.min(mask, cv2.GaussianBlur(mask, (5, 5), .95))
        alpha = cv2.resize(weight, (w, bottom-top)).astype(np.float32)/255.
        alpha[max(0, int(.92*h)-top):] = 0
        dst = frames[i][top:bottom]
        patch = cv2.resize(filled, (w, bottom-top), interpolation=cv2.INTER_CUBIC)
        dst[:] = cv2.blendLinear(patch, dst, alpha, 1-alpha)


def bands(regions):
    """Group by vertical proximity, retaining per-frame OCR membership."""
    spans = []
    for i, box in sorted(((i, b) for i, boxes in enumerate(regions) for b in boxes),
                         key=lambda p: p[1][1]):
        if not spans or box[1] > spans[-1][1] + .045:
            spans.append([box[1], box[3], [[] for _ in regions]])
        spans[-1][1] = max(spans[-1][1], box[3])
        spans[-1][2][i].append(box)
    return spans


def dense_caption(lanes):
    # Long-lived multiline titles need an original-resolution, shot-wide reference.
    return len(lanes) >= 40 and sum(
        len({round((box[1]+box[3])*9) for box in line}) >= 3
        and max(box[3] for box in line)-min(box[1] for box in line) > .14
        for line in lanes
    ) >= len(lanes)*.65


def process(frames, regions, model, stats):
    h, w = frames[0].shape[:2]
    for y0, y1, lanes in bands(regions):
        margin = round(.135*w)
        top = max(0, int(y0*h)-margin)
        bottom = min(h, round(y1*h)+margin)
        if dense_caption(lanes):
            if __package__:
                from .clip_detail import restore_fixed
            else:
                from clip_detail import restore_fixed
            if restore_fixed(frames, top, bottom, lanes, model, stats):
                continue
        for i in range(0, len(frames), 64):
            normal_band(frames[i:i+64], lanes[i:i+64], top, bottom, model, stats)


def cleaned_frames(reader, width, height, plan, net, stats):
    regions = plan["regions"]
    bounds = [0, *plan["cuts"], len(regions)]
    for start, stop in zip(bounds, bounds[1:]):
        wide = any(dense_caption(lanes) for _, _, lanes in bands(regions[start:stop]))
        limit = min(480 if wide else 64, max(1, (3000 if wide else 420)*1024**2//(width*height*3)))
        for offset in range(start, stop, limit):
            end = min(stop, offset+limit)
            frames = np.empty((end-offset, height, width, 3), np.uint8)
            for n, frame in enumerate(frames, offset):
                if reader.readinto(frame) != frame.nbytes:
                    raise ValueError(f"Missing frame {n}")
            process(frames, regions[offset:end], net, stats)
            yield from frames
