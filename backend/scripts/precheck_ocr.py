"""Sample full frames and preserve line positions for the content review timeline."""
# Adapted from ShotFlow 4.2.0, apps/shotflow-4/review-frame-ocr.py (c7ef3f0).
import time
import json
import pathlib
import sys

import cv2
from rapidocr_onnxruntime import RapidOCR


def run(video, output, duration, extra, targeted=False):
    capture = cv2.VideoCapture(video, cv2.CAP_FFMPEG)
    if not capture.isOpened():
        raise RuntimeError('视频无法解码')
    cv2.setNumThreads(1)
    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    interval = max(0.5, duration / 240)
    frames = []
    anchor, last_lines, last_t = None, [], -99
    calls = 0
    started = time.monotonic()
    try:
        # Keep secondary samples separate so scene detection still sees the normal grid.
        regular = {round(min(k * interval, max(0, duration-.05)),3) for k in range(241) if k * interval < duration}
        extra = {round(float(s),3) for s in extra if 0 <= float(s) < duration}
        if targeted:
            regular = set()
        for t in sorted(regular | extra):
            capture.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, image = capture.read()
            lines = []
            if ok:
                height, width = image.shape[:2]
                scale = min(1, 1280 / max(height, width))
                if scale < 1:
                    image = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))))
                height, width = image.shape[:2]
                thumb = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (180,320), interpolation=cv2.INTER_AREA)
                delta = cv2.absdiff(anchor,thumb) if anchor is not None else None
                if t not in extra and delta is not None and t-last_t < 5 and delta.mean() < 0.7 and int((delta > 18).sum()) < 6:
                    frames.append({'time':round(t,3),'lines':last_lines,'decoded':True,'reusedFrom':round(last_t,3)})
                    continue
                anchor, last_lines, last_t = thumb, lines, t
                calls += 1
                hits, _ = engine(image)
                for points, content, confidence in hits or []:
                    if not content.strip():
                        continue
                    xs = [min(1, max(0, point[0] / width)) for point in points]
                    ys = [min(1, max(0, point[1] / height)) for point in points]
                    lines.append({'text': content.strip(), 'confidence': round(float(confidence), 3),
                                  'box': {'x': min(xs), 'y': min(ys), 'width': max(xs) - min(xs),
                                          'height': max(ys) - min(ys)}})
            frames.append({'time': round(t, 3), 'lines': lines, 'decoded': bool(ok)})
    finally:
        capture.release()
    if not any(frame['decoded'] for frame in frames):
        raise RuntimeError('所有抽帧均解码失败')
    pathlib.Path(output).write_text(json.dumps({'frames': [x for x in frames if x['time'] in regular], 'extraFrames': [x for x in frames if x['time'] in extra], 'interval': interval, 'ocrCalls':calls,'ocrMs':round(1000*(time.monotonic()-started))}, ensure_ascii=False),
                                    encoding='utf-8')


if __name__ == '__main__':
    run(sys.argv[1], sys.argv[2], float(sys.argv[3]), json.loads(sys.argv[4]) if len(sys.argv)>4 else [], len(sys.argv)>5 and sys.argv[5]=='targeted')
