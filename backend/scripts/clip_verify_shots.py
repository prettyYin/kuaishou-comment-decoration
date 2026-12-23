"""Small local OCR process for clean library files. No uploads."""
import json
import sys

import cv2
from rapidocr_onnxruntime import RapidOCR


def inspect(path, detector):
    cap = cv2.VideoCapture(path)
    rows, index, dark = [], 0, 0
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, round(cap.get(cv2.CAP_PROP_FPS) * .5))
    try:
        while cap.grab():
            if index % step == 0 or index == count-1:
                ok, frame = cap.retrieve()
                if not ok:
                    raise ValueError("decode")
                h, w = frame.shape[:2]
                if cv2.mean(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))[0] < 4:
                    dark += 1
                boxes, _ = detector(frame[:round(.92*h)], use_cls=False)
                for polygon, text, confidence in boxes or []:
                    x, y = zip(*polygon)
                    rows.append(dict(text=text, confidence=confidence,
                                     box=[min(x)/w, min(y)/h, max(x)/w, max(y)/h]))
            index += 1
        if not index or index != count:
            raise ValueError("decode")
        return dict(rows=rows, dark=dark)
    finally:
        cap.release()


if __name__ == "__main__":
    ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1,
                   det_limit_side_len=640, det_limit_type="max", use_cls=False)
    for line in sys.stdin:
        try:
            result = inspect(json.loads(line), ocr)
            print(json.dumps(result), flush=True)
        except Exception:
            print("null", flush=True)
