"""Run with the local RapidOCR interpreter. Only read the frame-aligned preview."""
import json
import sys
from bisect import bisect_right
from pathlib import Path

import cv2
from rapidocr_onnxruntime import RapidOCR

STEP_MS = 500


def scan(work: Path, output: Path) -> None:
    info = json.loads((work / "index.json").read_bytes())
    times = info["frame_times_ms"]
    stop = round(info["duration_ms"])
    detector = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1,
                        det_limit_side_len=480, det_limit_type="max", use_cls=False)
    video = cv2.VideoCapture(str(work / "preview.mp4"))
    cursor = -1
    samples = []
    try:
        for start in range(0, stop, STEP_MS):
            end = min(start + STEP_MS, stop)
            target = max(0, bisect_right(times, (start + end) / 2) - 1)
            while cursor < target:
                if not video.grab():
                    raise RuntimeError("无法读取预览画面")
                cursor += 1
            ok, frame = video.retrieve()
            if not ok:
                raise RuntimeError("预览画面解码失败")
            h, w = frame.shape[:2]
            # The bottom registration strip in vertical ads is protected. Do
            # not infer dialogue from it or include it in the subtitle region.
            region = frame[:round(h * .92)] if h > w else frame
            boxes, _ = detector(region, use_cls=False)
            for polygon, text, confidence in boxes or []:
                if confidence < .80 or not text.strip():
                    continue
                x, y = zip(*polygon)
                samples.append(dict(start_ms=start, end_ms=end, text=text.strip(),
                                    confidence=round(confidence, 3),
                                    box=[round(min(x)/w, 4), round(min(y)/h, 4),
                                         round(max(x)/w, 4), round(max(y)/h, 4)]))
    finally:
        video.release()
    output.write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    scan(Path(sys.argv[1]), Path(sys.argv[2]))
