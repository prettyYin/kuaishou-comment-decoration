"""Real JPEG pages with synthetic texture. No customer media or example bank required."""
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.config import settings
from app.services import clip_actions as actions
from app.services.clip_thumbnails import MANIFEST, sheet_name


def _texture(seed: int):
    rng = np.random.default_rng(seed)
    return cv2.resize(rng.integers(5, 250, (64, 36), np.uint8), (144, 256))


def _scene(work, frames):
    positions = []
    for i, frame in enumerate(frames):
        positions.extend([i * 10, i * 10 + 4])
        page = np.hstack([frame, np.roll(frame, 2, axis=0)])
        (work / sheet_name(i)).write_bytes(cv2.imencode(".jpg", page)[1].tobytes())
    (work / MANIFEST).write_text(json.dumps(dict(columns=2, rows=1, frames=positions)))
    return [10 * i for i in range(len(frames) + 1)]


def _example(pair, name, stage, category="眼下遮瑕"):
    return actions.Example(signature=actions.signature(pair), category=category, name=name, stage=stage)


@pytest.fixture()
def demo(tmp_path):
    first = _texture(12)
    second = first.copy()
    second[110:182, 28:103] = _texture(21)[110:182, 28:103]
    third = first.copy()
    third[66:130, 12:110] = _texture(28)[66:130, 12:110]
    bounds = _scene(tmp_path, [first, second, third])
    frames = dict(actions.samples(tmp_path, bounds))
    examples = [_example(frames[1], "抹黑眼圈", 1), _example(frames[2], "单手抹开", 2),
                _example(frames[3], "单手抹开_展示美好", 2)]
    return bounds, examples


def test_actions_transfer_without_source_id_and_keep_independent_occurrences(tmp_path, demo):
    bounds, examples = demo
    group, = actions.classify(tmp_path, bounds, examples, set())
    assert group["name"] == "抹黑眼圈_单手抹开_展示美好"
    assert group["category"] == ["使用演示", "眼下遮瑕"]
    assert [m["shot"] for m in group["children"]] == [1, 2, 3]
    frames = [cv2.imdecode(np.frombuffer((tmp_path / sheet_name(i)).read_bytes(), np.uint8), 0)[:, :144]
              for i in range(3)]
    for frame in frames:
        frame[200:240] = 255  # different captions
    bounds = _scene(tmp_path, [_texture(7), *frames, *frames])
    groups = actions.classify(tmp_path, bounds, examples, set())
    assert [(g["first_shot"], g["last_shot"]) for g in groups] == [(2, 4), (5, 7)]
    assert groups[0]["name"] == groups[1]["name"] == group["name"]


def test_recognition_alone_cannot_join_different_views_or_bridge_gaps(tmp_path, demo):
    _, examples = demo
    bounds = _scene(tmp_path, [_texture(12), _texture(65)])
    other = _example(dict(actions.samples(tmp_path, bounds))[2], "单手抹开", 2)
    assert not actions.classify(tmp_path, bounds, [examples[0], other], set())
    bounds = _scene(tmp_path, [_texture(12), _texture(65), _texture(12)])
    assert not actions.classify(tmp_path, bounds, [examples[0], examples[1]], set())


def test_barriers_phase_conflicts_and_unknown_shots(tmp_path, demo):
    bounds, examples = demo
    assert not actions.classify(tmp_path, bounds, examples, {10, 20})
    assert not actions.classify(tmp_path, bounds, examples[::2], set())
    assert not actions.classify(tmp_path, bounds, [], set())
    first, second, _ = examples
    conflict = first.model_copy(update={"name": "另一动作"})
    assert not actions.classify(tmp_path, bounds, [first, conflict, second], set())
    assert not actions.classify(tmp_path, bounds, [first, second.model_copy(update={"category": "底妆"})], set())
    assert not actions.classify(tmp_path, bounds, [first.model_copy(update={"stage": 3}), second], set())


def test_local_index_scoping_cache_and_edited_shots(tmp_path, monkeypatch, demo):
    bounds, examples = demo
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path.parent))
    source = SimpleNamespace(id=4, brand_id=3, spu_id=2, work_key=tmp_path.name, stream_info={"frame_count": 30})
    revision = SimpleNamespace(version=2, cuts=bounds[1:-1])
    path = actions.examples_path(3, 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(brand_id=3, spu_id=2, examples=[e.model_dump() for e in examples])
    actions.publish(path, {**data, "brand_id": 9})
    assert not actions.material_groups(source, revision, set())
    actions.publish(path, data)
    groups = actions.material_groups(source, revision, set())
    assert len(groups) == 1
    assert actions.material_groups(source, revision, set()) == groups
    assert not actions.material_groups(source, revision, {10, 20})
    assert not actions.material_groups(source, SimpleNamespace(version=3, cuts=[11, 20]), set())
    actions.publish(path, {**data, "examples": []})
    assert not actions.material_groups(source, revision, set())
    path.write_text("{")
    assert not actions.material_groups(source, revision, set())
