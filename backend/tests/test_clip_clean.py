import numpy as np
import pytest

from app.services.clip_clean import overlay, plan_regions
from scripts.clip_inpaint import repair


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
    repair(frame, [], Fill())
    assert frame.min() == 255
    repair(frame, [[.2, .85, .8, .92], [.1, .06, .45, .12]], Fill())
    assert not frame[848, 270].any()
    assert not frame[86, 135].any()
    assert frame[220:750].min() == frame[883:].min() == 255
