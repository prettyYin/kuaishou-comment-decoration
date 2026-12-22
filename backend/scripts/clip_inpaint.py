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


def regions(boxes, width, height):
    """Combine nearby lines and keep disjoint titles and dialogue separate."""
    bands = []
    for box in sorted(boxes, key=lambda b: b[1]):
        if not bands or box[1] > bands[-1][1] + .043:
            bands.append(([box], box[3]))
        else:
            group, bottom = bands[-1]
            group.append(box)
            bands[-1] = group, max(bottom, box[3])
    for group, bottom in bands:
        center = round((group[0][1]+bottom)*height/2)
        h = min(height, max(round(width/2), round((bottom-group[0][1])*height*1.65)))
        y = min(max(0, center-h//2), height-h)
        yield y, y+h, group


def repair(image, boxes, model):
    h, w = image.shape[:2]
    for top, stop, group in regions(boxes, w, h):
        roi = image[top:stop]
        rh = stop-top
        patch = cv2.resize(roi, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        mask = np.zeros((HEIGHT, WIDTH), np.uint8)
        for x0, y0, x1, y1 in group:
            a, b = round(x0*WIDTH), round(x1*WIDTH)
            c, d = round((y0*h-top)*HEIGHT/rh), round((y1*h-top)*HEIGHT/rh)
            d = min(d, int((.92*h-top)*HEIGHT/rh))
            mask[max(0,c):d, a:b] = 255
        if not mask.any():
            continue
        result = model.run(None, {
            "image": np.ascontiguousarray(patch.transpose(2, 0, 1)[None, ::-1]),
            "mask": cv2.bitwise_not(mask)[None, None],
        })[0][0, ::-1].transpose(1, 2, 0)
        # Composite only the masked pixels into the original-resolution frame.
        # The soft seam stays inside the editable area.
        x, y, pw, ph = cv2.boundingRect(mask)
        if not pw or not ph:
            continue
        x1, x2 = round(x*w/WIDTH), round((x+pw)*w/WIDTH)
        y1, y2 = round(y*rh/HEIGHT), round((y+ph)*rh/HEIGHT)
        size = (x2-x1, y2-y1)
        fill = cv2.resize(result[y:y+ph, x:x+pw], size, interpolation=cv2.INTER_CUBIC)
        alpha = cv2.GaussianBlur(mask, (5, 5), .85)
        alpha = cv2.min(alpha, mask)
        blend = cv2.resize(alpha[y:y+ph, x:x+pw], size).astype(np.float32) / 255
        dest = roi[y1:y2, x1:x2]
        dest[:] = cv2.blendLinear(fill, dest, blend, 1-blend)


def render(index: Path, recipe: Path, target: Path, model: Path):
    import av

    cv2.setNumThreads(1)
    info = json.loads(index.read_bytes())
    plan = json.loads(recipe.read_bytes())
    net = session(model)
    w, h = info["width"], info["height"]
    clock = Fraction(*info["time_base"])
    pts = info["frame_pts"] + [info["end_pts"]]
    durations = {p-pts[0]: q-p for p, q in zip(pts, pts[1:])}
    cuts = set(plan["cuts"])
    frames = plan["regions"]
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

        for i, boxes in enumerate(frames):
            raw = sys.stdin.buffer.read(w*h*3)
            if len(raw) != w*h*3:
                raise ValueError(f"Missing frame {i}")
            img = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
            if boxes:
                img = img.copy()
                repair(img, boxes, net)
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


if __name__ == "__main__":
    render(*map(Path, sys.argv[1:]))
