"""Local MI-GAN inference. Isolated from the speech worker's ONNX runtime."""
import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

MODEL_SHA256 = "593EBA0B7E04730F1B61C0A3CBCA68D97D8D6A7FF5C6A44A7B9D7FCD880FC5AE"
HEIGHT, WIDTH = 128, 256


def session(model: Path):
    import onnx
    import onnxruntime as ort
    from onnx import numpy_helper

    data = model.read_bytes()
    if hashlib.sha256(data).hexdigest().upper() != MODEL_SHA256:
        raise ValueError("MI-GAN model checksum mismatch")
    # The pinned MI-GAN generator is fully convolutional. Use a 2:1 strip
    # instead of stretching text to a square. Keep the learned kernels, crop
    # the constant noise maps and fix the two spatial resize dimensions.
    graph = onnx.load_model_from_string(data)
    for weight in graph.graph.initializer:
        a = numpy_helper.to_array(weight)
        if a.shape == (2,) and list(a) == [512, 512]:
            a = np.asarray([HEIGHT, WIDTH], dtype=a.dtype)
        elif a.ndim == 2 or (a.ndim == 4 and a.shape[:2] == (1, 1)):
            a = a[..., :a.shape[-2]*HEIGHT//512, :a.shape[-1]*WIDTH//512]
        else:
            continue
        weight.CopyFrom(numpy_helper.from_array(a, weight.name))
    for item in [*graph.graph.input, *graph.graph.output]:
        dims = item.type.tensor_type.shape.dim
        for i, size in [(0, 1), (2, HEIGHT), (3, WIDTH)]:
            dims[i].dim_value = size
    options = ort.SessionOptions()
    options.intra_op_num_threads = 5
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(graph.SerializeToString(), options, providers=["CPUExecutionProvider"])


def render(index: Path, recipe: Path, target: Path, model: Path):
    import av
    # Isolated mode (-I) intentionally excludes the working directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from clip_temporal import cleaned_frames

    cv2.setNumThreads(1)
    info = json.loads(index.read_bytes())
    plan = json.loads(recipe.read_bytes())
    net = session(model)
    w, h = info["width"], info["height"]
    clock = Fraction(*info["time_base"])
    pts = info["frame_pts"] + [info["end_pts"]]
    durations = {p-pts[0]: q-p for p, q in zip(pts, pts[1:])}
    cuts = set(plan["cuts"])
    stats = {"borrowed_pixels": 0, "model_pixels": 0, "detail": []}
    if len(plan["regions"]) != info["frame_count"]:
        raise ValueError("Incomplete region plan")
    with av.open(str(target), "w") as output:
        stream = output.add_stream("libx264", rate=Fraction(str(info["fps"])).limit_denominator(1001))
        codec = stream.codec_context
        codec.width, codec.height = w+w%2, h+h%2
        stream.time_base = codec.time_base = clock
        codec.pix_fmt = "yuv420p"
        codec.options = {"preset": "veryfast", "crf": "17", "bf": "0", "g": "48",
                         "threads": "3", "sc_threshold": "0", "forced-idr": "1"}

        def mux(packets):
            for packet in packets:
                packet.duration = durations[packet.pts]
                output.mux(packet)

        for i, img in enumerate(cleaned_frames(sys.stdin.buffer, w, h, plan, net, stats)):
            if w % 2 or h % 2:
                img = cv2.copyMakeBorder(img, 0, h%2, 0, w%2, cv2.BORDER_REPLICATE)
            frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            frame.time_base, frame.pts = clock, pts[i]-pts[0]
            if i in cuts:
                frame.pict_type = av.video.frame.PictureType.I
            mux(stream.encode(frame))
            if i % 60 == 0:
                print(i, flush=True)
        mux(stream.encode())
        if sys.stdin.buffer.read(1):
            raise ValueError("Frame count exceeds index")
    target.with_name("temporal.json").write_text(json.dumps(stats), encoding="utf-8")


if __name__ == "__main__":
    render(*map(Path, sys.argv[1:]))
