"""Detail recovery for persistent, multiline overlays in a single shot.

Find a text stencil in screen space, build a background in the coordinates of
a sharp observation, then project it back under the moving foreground.
"""
from __future__ import annotations

import cv2
import numpy as np

if __package__:
    from .clip_temporal import infer, local_fill
else:
    from clip_temporal import infer, local_fill


def fixed_mask(images, top, height, lanes):
    """Only stationary, opaque strokes inside a repeated OCR band are eligible."""
    h, w = images[0].shape[:2]
    allowed = np.zeros((h, w), np.uint8)
    mean = np.zeros_like(allowed, dtype=np.float32)
    squared = mean.copy()
    for i, image in enumerate(images):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        cv2.accumulate(gray, mean)
        cv2.accumulateSquare(gray, squared)
        for left, start, right, end in lanes[i]:
            a, b = max(0, int(start*height)-top), min(h, int(min(.92, end)*height)-top)
            allowed[a:b, int(left*w):round(right*w)] = 255
    mean /= len(images)
    variance = squared/len(images) - mean*mean
    static = np.uint8(variance < 64)*allowed
    static = cv2.morphologyEx(static, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    mask = cv2.dilate(static, np.ones((5, 5), np.uint8))
    mask[max(0, int(.92*height)-top):] = 0
    ratio = cv2.countNonZero(mask) / max(1, cv2.countNonZero(allowed))
    # A still camera with an unchanging background can make the whole box look
    # stationary. Defer to the ordinary caption path if a stencil is ambiguous.
    if not .23 < ratio < .92:
        return None
    return mask


def features(sift, image, valid):
    points, values = sift.detectAndCompute(image, valid)
    if values is None or len(points) < 8:
        return None
    xy = np.array([p.pt for p in points], np.float32)
    return xy, np.sqrt(values / (values.sum(1)[:, None]+1e-7))


def matches(a, b):
    if a is None or b is None:
        return None
    pairs = cv2.BFMatcher().knnMatch(a[1], b[1], k=2)
    hits = [(m.queryIdx, m.trainIdx) for m, n in pairs if m.distance < .8*n.distance]
    if len(hits) < 10:
        return None
    x, y = zip(*hits)
    src, dst = a[0][list(x)], b[0][list(y)]
    tr, inliers = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=12, maxIters=1500)
    if (tr is None or inliers.sum() < max(10, len(hits)*.20)
            or not .68 < np.linalg.norm(tr[:, 0]) < 1.38):
        return None
    return src, dst, tr.astype(np.float32), int(inliers.sum())


class Motion:
    """Robust moving least squares. Fit local affine motion on a coarse grid."""
    def __init__(self, h, w):
        self.step = max(16, round(w/45))
        y, x = np.mgrid[0:h+self.step:self.step, 0:w+self.step:self.step].astype(np.float32)
        self.shape = x.shape + (2,)
        self.nodes = np.column_stack([x.ravel(), y.ravel()])
        self.pixels = np.stack(np.meshgrid(np.arange(w), np.arange(h)), 2).astype(np.float32)
        self.lookup = self.pixels / self.step

    def displacement(self, match):
        src, dst, tr, _ = match
        valid = np.linalg.norm(dst - (src@tr[:, :2].T + tr[:, 2]), axis=1) < 40
        src, delta = src[valid], (dst-src)[valid]
        # Restrict the solve on very textured or high-resolution frames.
        if len(src) > 480:
            ids = np.linspace(0, len(src)-1, 480, dtype=int)
            src, delta = src[ids], delta[ids]
        offset = src[None] - self.nodes[:, None]
        dist = np.sum(np.square(offset), 2)
        broad = np.exp(-dist/(2*105**2))
        local = np.exp(-dist/(2*62**2))
        cols = np.concatenate([offset/85., np.ones_like(dist)[..., None]], 2)

        def solve(weights, damping):
            wt = (cols*weights[:, :, None]).transpose(0, 2, 1)
            system = wt@cols + np.diag(np.float32([damping, damping, .00001]))
            return np.linalg.solve(system, wt@delta)[:, 2].reshape(self.shape)

        fit = solve(broad, .8)
        for scale, kernel in [(7, broad), (4, local), (2.5, local)]:
            estimate = cv2.remap(fit, src[:, None]/self.step, None, cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)[:, 0]
            error = np.linalg.norm(estimate-delta, axis=1)
            fit = solve(kernel/(1+(error/scale)**2), .55)
        return fit

    def coords(self, field):
        return self.pixels + cv2.remap(field, self.lookup, None, cv2.INTER_CUBIC,
                                      borderMode=cv2.BORDER_REPLICATE)


def tile_fill(image, mask, model):
    """Blend overlapping high-resolution repairs. Never replace an observed pixel."""
    height, width = mask.shape
    if height < 128 or width < 256:
        return local_fill(image, mask, model)
    total = np.zeros(image.shape, np.float32)
    weight = np.zeros(mask.shape, np.float32)
    window = np.maximum(.001, cv2.createHanningWindow((256, 128), cv2.CV_32F))**2
    for top in [*range(0, height-128, 80), height-128]:
        for left in [*range(0, width-256, 158), width-256]:
            area = np.s_[top:top+128, left:left+256]
            if not mask[area].any():
                continue
            prediction = infer(model, image[area], mask[area])
            weight[area] += window
            total[area] += prediction*window[..., None]
    result = image.copy()
    sel = mask > 0
    result[sel] = np.uint8(np.clip(total[sel]/weight[sel, None], 0, 255))
    return result


def reference(images, mask, fields, motion, anchor, model):
    # Restrict the reference stack's memory cost for large source resolutions.
    selection = mask > 0
    values, costs = [], []
    max_refs = min(80, max(5, 20_000_000//int(selection.sum())))
    for i in np.linspace(0, len(fields)-1, min(len(fields), max_refs), dtype=int):
        if i == anchor or fields[i] is None:
            continue
        coords = motion.coords(fields[i])
        candidate = cv2.remap(images[i], coords, None, cv2.INTER_LINEAR)
        visible = cv2.remap(cv2.bitwise_not(mask), coords, None, cv2.INTER_LINEAR) == 255
        shared = (visible & ~selection).astype(np.float32)
        delta = cv2.absdiff(candidate, images[anchor]).mean(2, dtype=np.float32)*shared
        cost = np.zeros_like(shared)
        for size, factor in [(55, .5), (113, .35), (175, .15)]:
            count = cv2.boxFilter(shared, -1, (size, size))
            cost += factor*(cv2.boxFilter(delta, -1, (size, size))+.45)/(count+.009)
        cost += np.linalg.norm(motion.pixels-coords, axis=2)*.018
        values.append(candidate[selection])
        costs.append(np.where(visible, cost, 1e3)[selection])
    if not costs:
        return None
    costs = np.stack(costs)
    best = costs.min(0)
    k = min(len(costs), 5)
    ids = np.argpartition(costs, k-1, axis=0)[:k]
    index = (ids, np.arange(len(best)))
    weights = np.exp(-(costs[index]-best)/3.)
    colors = (weights[..., None]*np.stack(values)[index]).sum(0)/weights.sum(0)[:, None]
    plate = images[anchor].copy()
    plate[selection] = np.uint8(np.clip(colors, 0, 255))
    missing = np.zeros_like(mask)
    missing[selection] = np.uint8(best > 38)*255
    kernel = np.ones((3, 3), np.uint8)
    missing = cv2.dilate(cv2.morphologyEx(missing, cv2.MORPH_CLOSE, kernel), kernel)
    plate = tile_fill(plate, missing, model)
    plate[~selection] = images[anchor][~selection]
    return plate, len(costs), int(np.count_nonzero(selection & (missing == 0)))


def occlusion(image, projected, mask):
    """Detect moving occluders using change on visible pixels and smooth foreground."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    delta = cv2.absdiff(image, projected).mean(2, dtype=np.float32)
    good = (mask == 0).astype(np.float32)
    small = cv2.erode(good, np.ones((3, 3), np.uint8))
    lum = cv2.GaussianBlur(gray, (3, 3), .7)
    grad = cv2.morphologyEx(lum, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    b, g, r = cv2.split(image)
    skin = ((gray > 105) & (r > g+8.) & (r > b+8.) & (cv2.absdiff(g, b) < 18)
            & (grad <= 10)).astype(np.float32)

    def mean(data, valid, k):
        return cv2.boxFilter(data*valid, -1, (k, k))/np.maximum(cv2.boxFilter(valid, -1, (k, k)), .025)

    score = np.zeros_like(good)
    for k, weight in [(67, .35), (119, .4), (173, .25)]:
        change = mean(np.minimum(delta, 90), good, k)
        smooth = mean(skin, small, k)
        vote = .48*np.clip((change-12)/29, 0, 1) + .52*np.clip((smooth-.13)/.55, 0, 1)
        score += weight*np.maximum(vote, np.clip((change-38)/32, 0, 1))
    score = np.clip((cv2.GaussianBlur(score, (31, 31), 7)-.50)/.19, 0, 1)
    return cv2.GaussianBlur(cv2.dilate(score, np.ones((41, 41), np.uint8)), (17, 17), 4)


def fill_foreground(image, hidden, model):
    """Use a wider context for a moving hand crossing multiple lines of text."""
    h, w = hidden.shape
    shape = (w//2, h//2)
    patch = cv2.resize(image, shape, interpolation=cv2.INTER_AREA)
    expanded = cv2.dilate(hidden, np.ones((3, 3), np.uint8))
    holes = cv2.resize(expanded, shape, interpolation=cv2.INTER_NEAREST)
    filled = tile_fill(patch, holes, model)
    result = image.copy()
    cv2.copyTo(cv2.resize(filled, (w, h), interpolation=cv2.INTER_CUBIC), hidden, result)
    return result

def restore_fixed(frames, top, bottom, lanes, model, stats):
    images = frames[:, top:bottom]
    h, w = images[0].shape[:2]
    if w < 320 or h < 128:
        return False
    mask = fixed_mask(images, top, frames.shape[1], lanes)
    if mask is None:
        return False
    valid = cv2.bitwise_not(cv2.dilate(mask, np.ones((9, 9), np.uint8)))
    _, y, _, line_height = cv2.boundingRect(mask)
    visible = valid[y:y+line_height] > 0

    def detail(image):
        gray = cv2.cvtColor(image[y:y+line_height], cv2.COLOR_BGR2GRAY)
        grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((5, 5), np.uint8))
        return np.count_nonzero((grad > 42) & visible) - np.count_nonzero((grad < 15) & visible)

    # Prefer the observation that exposes the most texture around the letters.
    anchor = max(range(len(images)), key=lambda i: detail(images[i]))
    sift = cv2.SIFT_create(nfeatures=3500, contrastThreshold=.026)
    baseline = features(sift, images[anchor], valid)
    if baseline is None:
        return False
    motion = Motion(h, w)
    forward = [None]*len(images)
    backward = [None]*len(images)
    backward[anchor] = np.zeros(motion.shape, np.float32)
    sample = set(np.linspace(0, len(frames)-1, min(80, len(frames)), dtype=int))
    for i, image in enumerate(images):
        if i == anchor:
            continue
        points = features(sift, image, valid)
        current = matches(points, baseline)
        if current is not None:
            backward[i] = motion.displacement(current)
        if i in sample:
            match = matches(baseline, points)
            if match is not None and match[3] >= 32:
                forward[i] = motion.displacement(match)

    result = reference(images, mask, forward, motion, anchor, model)
    if result is None:
        return False
    plate, count, restored = result
    report = dict(frames=len(images), anchor_offset=anchor, references=count,
                  mask_pixels=cv2.countNonZero(mask), borrowed_pixels=restored,
                  projected_frames=0, fallback_frames=0, occluded_frames=0)
    stats["detail"].append(report)
    weight = cv2.min(mask, cv2.GaussianBlur(mask, (5, 5), .85)).astype(np.float32)/255.
    for i, image in enumerate(images):
        field = backward[i]
        if field is None:
            report["fallback_frames"] += 1
            fill = tile_fill(image, mask, model)
        else:
            report["projected_frames"] += 1
            if (i != anchor and 0 < i < len(images)-1
                    and backward[i-1] is not None and backward[i+1] is not None):
                # Avoid temporal smoothing at abrupt motion changes.
                correction = (backward[i-1]+backward[i+1])*.5-field
                field = field + .35*np.clip(correction, -3, 3)
            uv = motion.coords(field)
            fill = cv2.remap(plate, uv, None, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
            if i != anchor:
                occ = occlusion(image, fill, mask)
                offscreen = ((uv[..., 0] < 0) | (uv[..., 0] >= w) |
                             (uv[..., 1] < 0) | (uv[..., 1] >= h))
                occ[offscreen] = 1
                hidden = np.uint8(occ > .10)*mask
                if hidden.any():
                    report["occluded_frames"] += 1
                    primed = image.copy()
                    cv2.copyTo(fill, mask, primed)
                    improved = fill_foreground(primed, hidden, model)
                    fill = cv2.blendLinear(improved, fill, occ, 1-occ)
        image[:] = cv2.blendLinear(fill, image, weight, 1-weight)
    return True
