"""Real JPEG pages with synthetic texture. No customer media or example bank required."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from app.config import settings
from app.services import clip_actions as actions
from app.services.clip_action_names import add_library_names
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
    assert group["display_name"] == group["name"]
    assert group["children"][1]["display_name"] == "眼下_单手抹开"
    assert {"黑眼圈", "眼下", "单手抹开", "展示美好"} <= set(group["search_terms"])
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


def test_negative_result_ends_application_before_positive_display(tmp_path, demo, monkeypatch):
    bounds, examples = demo
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path.parent))
    db = Mock()
    db.execute.return_value.one.return_value = (
        SimpleNamespace(stream_info={"frame_count": bounds[-1]}, work_key=tmp_path.name, content_sha256="a"*64),
        SimpleNamespace(cuts=bounds[1:-1]),
    )
    labels = tmp_path / "labels.json"
    source = dict(source_id=1, version=1, category="眼下遮瑕")
    actions.publish(labels, dict(brand_id=1, spu_id=1, examples=[
        dict(**source, shot=1, stage=1, name=examples[0].name),
        dict(**source, shot=2, stage=2, name="粉扑拍开_痛点展示", keywords=["卡纹卡粉"]),
        dict(**source, shot=3, stage=3, name="展示美好"),
    ]))
    bank = json.loads(build(labels, db).read_bytes())
    assert bank["action_keywords"] == [dict(content_sha256="a"*64, start_frame=10, end_frame=20,
                                            name="粉扑拍开_痛点展示", keywords=["卡纹卡粉"])]
    group, = actions.classify(tmp_path, bounds, [actions.Example.model_validate(e) for e in bank["examples"]], set())
    assert (group["first_shot"], group["last_shot"]) == (1, 2)
    assert group["children"][1]["display_name"] == "眼下_粉扑拍开_痛点展示"
    assert "展示美好" not in group["search_terms"]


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


def test_blend_then_display_preserves_both_actions_and_can_recover_a_missing_pose(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    base = _texture(70)
    views = [base, np.roll(base, 10, axis=0), np.roll(base, -10, axis=1), np.roll(base, -14, axis=0)]
    bounds = _scene(work, views)
    db = Mock()
    db.execute.return_value.one.return_value = (
        SimpleNamespace(stream_info={"frame_count": bounds[-1]}, work_key="work"),
        SimpleNamespace(cuts=bounds[1:-1]),
    )
    origin = dict(source_id=2, version=3, category="眼下遮瑕")
    labels = tmp_path / "input.json"
    actions.publish(labels, dict(brand_id=3, spu_id=2, examples=[
        dict(**origin, shot=1, stage=1, name="抹黑眼圈"),
        dict(**origin, shot=2, stage=2, name="双手抹开"),
        dict(**origin, shot=3, stage=2, name="双手抹开_展示美好"),
    ], display_runs=[dict(**origin, first_shot=3, last_shot=4)]))
    bank = json.loads(build(labels, db).read_bytes())["examples"]
    examples = [actions.Example.model_validate(e) for e in bank]
    assert examples[2].name == "双手抹开_展示美好" and examples[2].stage == 2
    assert examples[2].display_sets == examples[3].display_sets == [0]
    for refs, distance in [(examples, 0), (examples[:-1], None)]:
        group, = actions.classify(work, bounds, refs, set())
        assert group["name"] == "抹黑眼圈_双手抹开_展示美好"
        assert group["last_shot"] == 4 and group["children"][-1]["distance"] == distance
        limited, = actions.classify(work, bounds, refs, {30})
        assert limited["last_shot"] == 3
    # Without the explicit association, the extra pose is left unclassified.
    examples[2].display_sets.clear()
    assert actions.classify(work, bounds, examples[:-1], set())[0]["last_shot"] == 3


def test_sequence_reuses_ordered_groups_with_no_gaps_or_crossing_barriers(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    face = _texture(70)
    first = [face, np.roll(face, 10, axis=0)]
    second = [np.roll(face, -10, axis=1), np.roll(face, -14, axis=0)]
    bounds = _scene(work, first + second)
    db = Mock()
    db.execute.return_value.one.return_value = (
        SimpleNamespace(stream_info={"frame_count": bounds[-1]}, work_key="work"),
        SimpleNamespace(cuts=bounds[1:-1]),
    )
    origin = dict(source_id=7, version=1)
    training = dict(brand_id=1, spu_id=2, examples=[
        dict(**origin, shot=1, stage=1, name="点涂鼻翼", category="面部遮瑕"),
        dict(**origin, shot=2, stage=3, name="展示美好", category="面部遮瑕"),
        dict(**origin, shot=3, stage=1, name="涂抹脸颊", category="全脸底妆"),
        dict(**origin, shot=4, stage=2, name="粉扑拍开", category="全脸底妆"),
    ], sequences=[dict(**origin, parts=[
        dict(first_shot=1, last_shot=2, selling_point="遮盖"),
        dict(first_shot=3, last_shot=4, selling_point="防水"),
    ])])
    path = tmp_path / "input.json"
    actions.publish(path, training)
    dest = build(path, db)
    published = dest.read_bytes()
    bank = json.loads(published)
    assert "source_id" not in str(bank["sequences"])
    examples = [actions.Example.model_validate(e) for e in bank["examples"]]
    sequences = [actions.DemoSequence.model_validate(e) for e in bank["sequences"]]
    training["sequences"][0]["parts"][1]["first_shot"] = 2
    actions.publish(path, training)
    with pytest.raises(ValueError, match="互不重叠"):
        build(path, db)
    assert dest.read_bytes() == published

    def detect(views, barriers=()):
        return actions.classify(work, _scene(work, views), examples, set(barriers), sequences)

    group, = detect([_texture(21), *first, *second])
    assert (group["first_shot"], group["last_shot"]) == (2, 5)
    assert [c["shot"] for c in group["children"]] == [2, 3, 4, 5]
    assert [(g["first_shot"], g["last_shot"], g["selling_point"]) for g in group["parts"]] == [
        (2, 3, "遮盖"), (4, 5, "防水")]
    assert group["name"] == "点涂鼻翼_展示美好_涂抹脸颊_粉扑拍开"
    assert {"点涂鼻翼", "粉扑拍开", "遮盖", "防水"} <= set(group["search_terms"])
    assert all("search_terms" in shot for shot in group["children"])
    assert all("防水" not in shot["search_terms"] for shot in group["children"])
    for separate in (detect(first + second, {20}), detect(second + first),
                     detect(first + [_texture(21)] + second)):
        assert len(separate) == 2 and all("parts" not in g for g in separate)


def test_library_short_names_preserve_searchable_details_without_crossing_parts():
    def part(category, purpose, actions):
        return dict(category=["使用演示", category], selling_point=purpose,
                    name="_".join(actions), children=[dict(name=action) for action in actions])

    first = part("面部遮瑕", "遮盖", ["指示遮瑕部位", "点涂鼻翼", "点涂脸颊_点涂下颌", "单手抹开", "展示美好"])
    last = part("全脸底妆", "防水", ["涂抹眼下", "涂抹脸颊", "涂抹额头", "粉扑拍开", "展示美好"])
    full_name = first["name"] + "_" + last["name"]
    group = dict(category=["使用演示", "连续演示"], name=full_name, parts=[first, last],
                 children=first["children"] + last["children"])
    add_library_names(group)
    assert group["name"] == full_name
    assert group["display_name"] == "多部位点涂_单手抹开_全脸上妆_粉扑拍开"
    assert first["display_name"] == "多部位点涂_单手抹开_展示美好"
    assert last["display_name"] == "全脸上妆_粉扑拍开_展示美好"
    assert {"遮盖", "防水", "鼻翼", "下颌", "额头", "粉扑", *full_name.split("_")} <= set(group["search_terms"])
    assert not {"防水", "粉扑拍开"} & set(first["search_terms"])
    assert not {"遮盖", "点涂鼻翼"} & set(last["search_terms"])
    assert {"点涂脸颊", "点涂下颌", "下颌"} <= set(first["children"][2]["search_terms"])
    assert "鼻翼" not in first["children"][2]["search_terms"]
    assert last["children"][-1]["display_name"] == "全脸_展示美好"
    before = json.dumps(group)
    add_library_names(group)
    assert json.dumps(group) == before


def test_titles_only_combine_distinct_sites_and_known_context():
    group = dict(category=["使用演示", "新动作"], name="点涂鼻翼_点涂脸颊_点涂鼻翼",
                 children=[dict(name="展示美好")])
    add_library_names(group)
    assert group["display_name"] == group["name"]
    assert group["children"][0]["display_name"] == "展示美好"
    group["name"] = "眼下画色块_擦拭色块_涂抹遮瑕_粉扑拍开_展示遮盖对比"
    add_library_names(group)
    assert len(group["display_name"].split("_")) == 4
    assert "擦拭色块" in group["search_terms"]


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


def test_portraits_match_whole_sequences_and_keep_reused_singles_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    a = _texture(12)
    b = np.roll(a, 10, axis=0)
    c, d = _texture(72), _texture(34)
    bounds = _scene(work, [a, b, c, d])
    db = Mock()
    db.execute.return_value.one.return_value = (
        SimpleNamespace(stream_info={"frame_count": bounds[-1]}, work_key="work"),
        SimpleNamespace(cuts=bounds[1:-1]),
    )
    def ref(shot):
        return dict(source_id=1, version=2, first_shot=shot)

    training = dict(brand_id=2, spu_id=3, portraits=[
        dict(family_key="car", scene="车内", subtype="状态展示", actions=["侧脸远望", "闭眼睁眼"],
             keywords=["侧脸"], references=[ref(1)]),
        dict(family_key="mirror", scene="镜前", subtype="妆前妆后", actions=["变妆"], references=[ref(3)]),
        dict(family_key="street", scene="街头", subtype="状态展示", actions=["微笑"], references=[ref(4)]),
    ])
    path = tmp_path / "labels.json"
    actions.publish(path, training)
    bank = build(path, db)
    published = bank.read_bytes()
    assert "source_id" not in str(json.loads(published)["portraits"])
    # Reorder and repeat in a different source. Only the taught pair folds.
    bounds = _scene(work, [c, d, d, a, b, _texture(51), b, a])
    source = SimpleNamespace(id=22, brand_id=2, spu_id=3, work_key="work",
                             stream_info={"frame_count": bounds[-1]})
    rev = SimpleNamespace(version=4, cuts=bounds[1:-1])
    units = actions.material_units(source, rev, set())
    assert [(u["first_shot"], u["last_shot"]) for u in units] == [(1, 1), (2, 2), (3, 3), (4, 5)]
    assert units[0]["category"] == ["爆款美好妆造", "妆前妆后"]
    assert units[0]["search_terms"] == ["爆款美好妆造", "镜前", "变妆", "妆前妆后"]
    assert units[1]["family_key"] == units[2]["family_key"] == "street"
    assert units[1]["start_frame"] != units[2]["start_frame"]
    group, = actions.material_groups(source, rev, set())
    assert group["name"] == "车内_侧脸远望_闭眼睁眼"
    assert "侧脸" in group["search_terms"]
    assert [c["shot"] for c in group["children"]] == [4, 5]
    assert not actions.material_groups(source, rev, {40})
    assert len(actions.material_units(source, rev, {40})) == 3
    _scene(work, [a, b, c, d])
    training["portraits"][2]["references"] = [ref(3)]
    actions.publish(path, training)
    with pytest.raises(ValueError, match="冲突"):
        build(path, db)
    assert bank.read_bytes() == published


def test_portrait_origins_are_confirmed_per_use_not_per_action_or_source(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    smile, walk = _texture(12), _texture(45)
    bounds = _scene(work, [smile, walk, smile, smile])
    source = SimpleNamespace(id=1, brand_id=2, spu_id=3, work_key="work",
                             content_sha256="a" * 64, stream_info={"frame_count": bounds[-1]})
    revision = SimpleNamespace(version=1, cuts=bounds[1:-1])
    db = Mock()
    db.execute.return_value.one.return_value = (source, revision)

    def ref(shot, origin):
        return dict(source_id=1, version=1, first_shot=shot, origin_key=origin)

    training = dict(brand_id=2, spu_id=3, portraits=[
        dict(family_key="smile", scene="室内", subtype="状态展示", actions=["微笑"],
             references=[ref(1, "original-A"), ref(3, "original-B")]),
        dict(family_key="walk", scene="街头", subtype="状态展示", actions=["行走"],
             references=[ref(2, "original-A")]),
    ])
    path = tmp_path / "labels.json"
    actions.publish(path, training)
    dest = build(path, db)
    published = dest.read_bytes()
    units = actions.material_units(source, revision, set())
    assert [u.get("origin_key") for u in units] == ["original-A", "original-A", "original-B", None]
    assert [u["name"] for u in units] == ["室内_微笑", "街头_行走", "室内_微笑", "室内_微笑"]
    assert units[3]["origin_candidates"] == ["original-A", "original-B"]
    assert not actions.material_groups(source, revision, set())
    # An unrelated cut revision keeps existing confirmed spans. A new video
    # with identical frames and shot numbers receives suggestions only.
    revised = actions.material_units(source, SimpleNamespace(version=2, cuts=[10, 20, 31]), set())
    assert [u.get("origin_key") for u in revised] == ["original-A", "original-A"]
    source.content_sha256 = "b" * 64
    candidates = actions.material_units(source, revision, set())
    assert all("origin_key" not in u for u in candidates)
    assert candidates[1]["origin_candidates"] == ["original-A"]
    training["portraits"][0]["references"].append(ref(1, "another"))
    actions.publish(path, training)
    with pytest.raises(ValueError, match="两条创作者原片"):
        build(path, db)
    assert dest.read_bytes() == published


def test_portrait_boundary_is_private_and_scoped_to_source_and_original_cuts(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    bounds = _scene(work, [_texture(1), _texture(2)])
    source = SimpleNamespace(id=1, brand_id=2, spu_id=3, work_key="work",
                             content_sha256="a"*64, stream_info={"frame_count": 20})
    rev = SimpleNamespace(version=1, cuts=[10])
    db = Mock()
    db.execute.return_value.one.return_value = (source, rev)
    training = dict(brand_id=2, spu_id=3, portraits=[
        dict(family_key=key, scene=scene, subtype=kind, actions=[action],
             references=[dict(source_id=1, version=1, first_shot=i, origin_key=key)])
        for i, key, scene, kind, action in [(1, "a", "室内", "状态展示", "微笑拨发"),
                                             (2, "b", "正脸", "妆前妆后", "抬眼变妆")]
    ], portrait_cuts=[dict(source_id=1, version=1, first_shot=1, boundary=7)])
    path = tmp_path / "labels.json"
    actions.publish(path, training)
    monkeypatch.setattr("scripts.clip_actions._interval_signature",
                        lambda work, start, end: actions.signature([_texture(start+27), _texture(end+57)]))
    build(path, db)
    units = actions.material_units(source, rev, set())
    assert [(u["start_frame"], u["end_frame"]) for u in units] == [(0, 7), (7, 20)]
    assert [u["review_range"] for u in units] == [[0, 10], [10, 20]]
    assert [u["origin_key"] for u in units] == ["a", "b"]
    assert rev.cuts == bounds[1:-1] and not actions.material_groups(source, rev, set())
    assert not actions.material_units(source, rev, {10})
    assert not actions.material_units(source, SimpleNamespace(version=2, cuts=[9]), set())
    source.content_sha256 = "b"*64
    assert not actions.material_units(source, rev, set())
    training["portrait_cuts"][0]["boundary"] = 1
    actions.publish(path, training)
    with pytest.raises(ValueError, match="过短"):
        build(path, db)
