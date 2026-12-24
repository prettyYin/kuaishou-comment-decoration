"""Local, in-memory comparison of presenters at the ends of recommendation segments."""
from functools import lru_cache
from pathlib import Path
import os
import threading

import cv2
import numpy as np

from app.services.clip_lab_storage import media_path
from app.services.clip_library_media import stamp

_lock = threading.Lock()


@lru_cache(maxsize=1)
def _models(root):
    return (cv2.FaceDetectorYN.create(str(root/"face_detection_yunet_2023mar.onnx"), "", (320, 320), .8),
            cv2.FaceRecognizerSF.create(str(root/"face_recognition_sface_2021dec.onnx"), ""))


@lru_cache(maxsize=128)
def _samples(path, signature, points, root):
    detector, encoder = _models(root)
    capture = cv2.VideoCapture(str(path))
    result = []
    try:
        for ms in points:
            capture.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, image = capture.read()
            if not ok:
                continue
            h, w = image.shape[:2]
            factor = 448/max(w, h)
            image = cv2.resize(image, (round(w*factor), round(h*factor)))
            detector.setInputSize(image.shape[1::-1])
            _, faces = detector.detect(image)
            if faces is None:
                continue
            face = max(faces, key=lambda f: f[2]*f[3])
            if face[2] < .17*min(image.shape[:2]):
                continue
            vec = encoder.feature(encoder.alignCrop(image, face)).ravel()
            result.append(vec / max(np.linalg.norm(vec), 1e-9))
    finally:
        capture.release()
    return result


def samples(movie, span):
    # Never propagate the identities of cutaway models to the presenter.
    root = Path(os.getenv("CLIP_FACE_MODELS") or Path(__file__).resolve().parents[2]/"data/clip-lab/models")
    path = media_path(movie.source.work_key)/"preview.mp4"
    a, b = (movie.times[x] for x in span)
    cuts = [movie.times[x] for x in movie.revision.cuts if span[0] < x < span[1]]
    points = [a + min(1100, ((cuts or [b])[0]-a)*.52), b - min(1100, (b-(cuts or [a])[-1])*.52)]
    try:
        with _lock:
            return _samples(path, stamp(path), tuple(round(x) for x in points), root)
    except (OSError, cv2.error, AttributeError):
        return []


def same(a, b):
    return any(float(x @ y) >= .36 for x in a for y in b)
