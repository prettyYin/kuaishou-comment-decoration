"""Real JPEG pages with synthetic texture. No customer media or example bank required."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from app.config import settings
from app.services import clip_actions as actions
from app.services.clip_thumbnails import MANIFEST, sheet_name
from scripts.clip_actions import build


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


def test_developer_display_run_follows_a_demo_across_camera_change(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    first = _texture(12)
    result = first.copy()
    result[66:130, 12:110] = _texture(28)[66:130, 12:110]
    views = [_texture(70), _texture(71), _texture(72)]
    bounds = _scene(work, [first, result, *views])
    db = Mock()
    db.execute.return_value.one.return_value = (
        SimpleNamespace(stream_info={"frame_count": bounds[-1]}, work_key="work"),
        SimpleNamespace(cuts=bounds[1:-1]),
    )
    provenance = dict(source_id=1, version=2, category="眼下遮瑕")
    training = dict(brand_id=2, spu_id=3, examples=[
        dict(**provenance, shot=1, stage=1, name="抹黑眼圈_单手抹开"),
        dict(**provenance, shot=2, stage=3, name="展示美好"),
    ], display_runs=[dict(**provenance, first_shot=2, last_shot=5)])
    labels = tmp_path / "labels.json"
    actions.publish(labels, training)
    path = build(labels, db)
    published = path.read_bytes()
    records = json.loads(published)["examples"]
    assert len(records) == 5 and all("source_id" not in e and "shot" not in e for e in records)
    examples = [actions.Example.model_validate(e) for e in records]
    # Move and reorder the views. No shot number from training applies here.
    bounds = _scene(work, [_texture(67), first, result, *reversed(views), _texture(75)])
    group, = actions.classify(work, bounds, examples, set())
    assert (group["first_shot"], group["last_shot"]) == (2, 6)
    assert group["name"] == "抹黑眼圈_单手抹开_展示美好"
    assert [c["name"] for c in group["children"]] == ["抹黑眼圈_单手抹开"] + ["展示美好"] * 4
    split = actions.classify(work, bounds, examples, {30})
    assert [(g["first_shot"], g["last_shot"]) for g in split] == [(2, 3), (4, 6)]
    assert split[1]["name"] == "展示美好"
    training["display_runs"][0]["first_shot"] = 1
    actions.publish(labels, training)
    with pytest.raises(ValueError, match="冲突"):
        build(labels, db)
    training["display_runs"][0]["first_shot"] = 5
    actions.publish(labels, training)
    with pytest.raises(ValueError, match="至少两个"):
        build(labels, db)
    assert path.read_bytes() == published


def test_new_pose_needs_two_distinct_confirmed_views_and_cannot_propagate(tmp_path):
    first = _texture(70)
    second = np.roll(first, 10, axis=0)
    unseen = np.roll(first, -10, axis=1)
    other = first.copy()
    other[54:173, 27:117] = _texture(71)[54:173, 27:117]  # same border, different subject
    bounds = _scene(tmp_path, [first, second, unseen])
    frames = dict(actions.samples(tmp_path, bounds))
    anchors = [_example(frames[n], "展示美好", 3).model_copy(update={"display_sets": [0]})
               for n in (1, 2)]

    def spans(views, examples=anchors, barriers=None):
        b = _scene(tmp_path, views)
        return [(g["first_shot"], g["last_shot"]) for g in
                actions.classify(tmp_path, b, examples, barriers or set())]

    for index in range(3):
        views = [first, second]
        views.insert(index, unseen)
        group, = actions.classify(tmp_path, _scene(tmp_path, views), anchors, set())
        assert [c["distance"] for c in group["children"]] == [
            None if i == index else 0 for i in range(3)
        ]
    assert spans([first, second, unseen, unseen]) == [(1, 3)]
    assert spans([first, first, unseen]) == [(1, 2)]
    assert spans([first, second, other]) == [(1, 2)]
    assert spans([first, unseen, second], barriers={10}) == []
    assert spans([first, unseen, second], barriers={20}) == []
    assert spans([first, second, unseen], barriers={20}) == [(1, 2)]
    separate = anchors[1].model_copy(update={"display_sets": [1]})
    assert spans([first, second, unseen], [anchors[0], separate]) == []
    # Conflicting labels must never be silently replaced by a guessed pose.
    conflict = [_example(frames[3], name, 1) for name in ("抹黑眼圈", "旋转出料")]
    assert spans([first, unseen, second], anchors + conflict) == []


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
