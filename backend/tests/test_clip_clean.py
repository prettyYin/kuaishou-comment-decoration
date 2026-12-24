import numpy as np
import pytest

from app.services.clip_clean import overlay, plan_regions
from scripts import clip_detail, clip_temporal


def detection(start, text="使用后展示", box=(.25, .72, .75, .77)):
    return dict(start_ms=start, end_ms=start+500, text=text, box=box, confidence=.95)


@pytest.mark.parametrize("text,top", [
    ("备案编号", .72), ("部分内容由 AI 生成", .15), ("仅供参考", .5),
    ("产品使用说明", .93), ("13:35蓝色", .25), ("Starbucks", .27),
])
def test_protected_or_scene_text(text, top):
    assert overlay(detection(0, text, [.2, top, .7, top+.04])) is None


def test_caption_does_not_cross_into_blank_shot():
    times = list(range(0, 2000, 40))
    boxes = plan_regions([detection(0)], times, [12])
    assert all(boxes[:12]) and not any(boxes[12:])
    assert not any(plan_regions([], times, []))
    # A short insert between two matching caption lanes has no probe of its own.
    boxes = plan_regions([detection(0), detection(500)], times, [10, 16, 25])
    assert all(boxes[:25]) and not any(boxes[25:])


def test_title_gap_requires_similar_text_and_position():
    times = list(range(0, 3600, 40))
    title = (.05, .06, .58, .1)
    first = detection(0, "爱用好物分享", title)
    last = detection(3000, "爱用好物分享", title)
    assert plan_regions([first, last], times, [14, 75])[40]
    other = detection(3000, "产品使用说明", title)
    assert not plan_regions([first, other], times, [14, 75])[40]


def test_inpainting_preserves_outside_pixels_and_legal_strip():
    class Fill:
        def run(self, _, inputs):
            return [np.zeros_like(inputs["image"])]

    frame = np.full((960, 540, 3), 255, dtype=np.uint8)
    stats = {"borrowed_pixels": 0, "model_pixels": 0, "detail": []}
    clip_temporal.process(frame[None], [[]], Fill(), stats)
    assert frame.min() == 255
    clip_temporal.process(frame[None], [[[.2, .85, .8, .92], [.1, .06, .45, .12]]], Fill(), stats)
    assert not frame[848, 270].any()
    assert not frame[86, 135].any()
    assert frame[220:750].min() == frame[883:].min() == 255


def test_shot_boundaries_isolate_reference_frames(monkeypatch):
    from io import BytesIO

    frames = np.repeat(np.arange(12, dtype=np.uint8), 6*8*3).reshape(12, 6, 8, 3)
    plan = {"cuts": [1, 5, 6], "regions": [[] for _ in frames]}
    seen = []

    def record(chunk, lanes, model, stats):
        seen.append(chunk[:, 0, 0, 0].tolist())

    monkeypatch.setattr(clip_temporal, "process", record)
    result = list(clip_temporal.cleaned_frames(BytesIO(frames.tobytes()), 8, 6, plan, None, {}))
    assert seen == [[0], [1, 2, 3, 4], [5], [6, 7, 8, 9, 10, 11]]
    assert np.array_equal(np.array(result), frames)


def test_borrow_excludes_donor_text_and_bad_registration():
    src = np.full((90, 240, 3), 90, np.uint8)
    mask = np.zeros(src.shape[:2], np.uint8)
    mask[40:50, 40:200] = 255
    src[mask > 0] = 255
    donor = np.full_like(src, 90)
    donor[40:50, 40:200] = 73
    blocked = np.zeros_like(mask)
    blocked[:, 120:] = 255
    identity = np.eye(2, 3, dtype=np.float32)
    recovered, holes = clip_temporal.borrow(src, mask, [
        (np.full_like(src, 230), np.zeros_like(mask), identity),
        (donor, blocked, identity),
    ])
    assert recovered[45, 70].tolist() == [73]*3
    assert not holes[45, 70] and holes[45, 170]
    assert np.array_equal(src[mask == 0], recovered[mask == 0])


def test_static_strokes_and_motion_estimation():
    images = np.random.default_rng(1).integers(0, 250, (42, 220, 320, 3), dtype=np.uint8)
    # Four stationary stripes with fully visible texture between them.
    for y in range(60, 160, 28):
        images[:, y:y+10, 40:280] = 255
    lanes = [[[.12, .26, .88, .74]] for _ in images]
    mask = clip_detail.fixed_mask(images, 0, 220, lanes)
    assert mask[64, 120] and not mask[80, 120]
    assert clip_detail.fixed_mask([images[0]]*42, 0, 220, lanes) is None
    motion = clip_detail.Motion(220, 320)
    src = np.array([(i, j) for i in range(10, 300, 32) for j in range(15, 210, 32)], np.float32)
    tr = np.float32([[1, 0, 18], [0, 1, -9]])
    dest = src + tr[:, 2]
    dest[:3] = 1000
    coords = motion.coords(motion.displacement((src, dest, tr, len(src)-3)))
    assert np.allclose(coords[100, 120], [138, 91], atol=.5)


def test_overlapping_tiles_keep_known_pixels_and_cover_borders():
    class Fill:
        def run(self, _, inputs):
            return [np.full_like(inputs["image"], 127)]

    frame = np.zeros((278, 488, 3), np.uint8)
    holes = np.full(frame.shape[:2], 255, np.uint8)
    holes[10:40, 10:40] = 0
    result = clip_detail.tile_fill(frame, holes, Fill())
    assert result[holes == 0].max() == 0
    assert result[holes > 0].min() >= 126


def test_persistent_title_uses_actual_observations_and_keeps_every_frame():
    class Model:
        def run(self, _, inputs):
            return [np.full_like(inputs["image"], 88)]

    # Text stays still in screen space. A feature-rich background moves behind it.
    texture = np.random.default_rng(74).integers(0, 255, (240, 220, 3), dtype=np.uint8)
    backdrop = np.repeat(np.repeat(texture, 2, axis=0), 2, axis=1)
    frames = np.stack([backdrop[2*i:2*i+400, :400] for i in range(40)])
    clean = frames.copy()
    lanes = []
    for top in (230, 252, 274, 296):
        frames[:, top:top+12, 98:296] = 255
        lanes.append([.24, (top-3)/400, .75, (top+15)/400])
    stats = {"borrowed_pixels": 0, "model_pixels": 0, "detail": []}
    clip_temporal.process(frames, [lanes]*40, Model(), stats)
    entry, = stats["detail"]
    assert entry["projected_frames"] + entry["fallback_frames"] == len(frames)
    assert entry["references"] > 0 and entry["borrowed_pixels"] > 0
    assert np.array_equal(frames[:, :220], clean[:, :220])
    assert np.array_equal(frames[:, 320:], clean[:, 320:])
    assert frames[:, 235, 150:270].mean() < 200


def test_trial_projection_boundaries_and_window_alignment():
    from scripts.clip_propainter_trial import composite, windows

    source = np.random.default_rng(7).integers(0, 255, (80, 90, 3), dtype=np.uint8)
    frame = source.copy()
    alpha = np.zeros((40, 90), np.float32)
    alpha[10:30, 20:70] = 1
    composite(frame, 20, np.full((20, 45, 3), 44, np.uint8), alpha)
    assert (frame[30:50, 20:70] == 44).all()
    frame[30:50, 20:70] = source[30:50, 20:70]
    assert np.array_equal(frame, source)
    for length in (4, 12, 13, 457, 458):
        ids = np.arange(length)
        seen = []
        for a, b, inner, dest in windows(length, 12, 4):
            assert 0 <= a < b <= length
            assert np.array_equal(ids[a:b][inner], ids[dest])
            seen.extend(ids[dest])
        assert seen == ids.tolist()
