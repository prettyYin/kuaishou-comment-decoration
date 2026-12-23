from types import SimpleNamespace

import pytest

from app.services import clip_candidates as c
from app.services.clip_catalog import CatalogLabel


def asset(key, source, *, kind="shot", length=100, frames=(0, 100), uses=("展示",),
          role="positive", features=(), scene=None, copies=(), requires=(), speech=False):
    return SimpleNamespace(id=key, source_id=source, spu_id=1, family_key=None, kind=kind,
                           duration_ms=length, start_frame=frames[0], end_frame=frames[1],
                           profile=dict(uses=uses, features=features, role=role, speech=speech,
                                        copies=copies, scene=scene, requires=requires))


def test_groups_do_not_imply_actions_or_identity():
    target = asset(1, 1, kind="demo", requires=["眼下"])
    single = asset(2, 2, features=["眼下"])
    longer = asset(3, 3, length=105, features=["刷头", "眼下"], kind="demo")
    short = asset(4, 4, length=99, features=["刷头", "眼下"])
    pain = asset(5, 5, features=["刷头", "眼下"], role="pain")
    talking = asset(6, 6, features=["刷头", "眼下"], speech=True)
    other = asset(7, 7, features=["手背"])
    portrait = asset(8, 8, features=["眼下"])
    portrait.family_key = "separate"
    pool = c.Pool([target, single, longer, short, pain, talking, other, portrait])
    assert pool.find(c.View(target)).choices == [c.View(single), c.View(longer)]
    assert pool.find(c.View(target), required=["刷头"]).choices == [c.View(longer)]
    assert pool.find(c.View(target), required=["刷头"], duration=99).choices == [c.View(short), c.View(longer)]
    assert pool.find(c.View(talking)).reason
    assert not pool.find(c.View(target), local=True).choices


def test_same_take_only_blocks_the_overlapping_part():
    shared = dict(start=40, end=80, token="same", offset=2)
    cut = asset(1, 1, copies=[shared])
    cut.profile["spans"] = [
        dict(start=0, end=32, name="动作", duration_ms=32, uses=["展示"], features=[]),
        dict(start=32, end=40, name="转场", duration_ms=8, uses=[]),
        dict(start=40, end=100, name="成妆", duration_ms=60, uses=["展示"], features=[])]
    target = asset(2, 2, length=30, copies=[dict(start=10, end=20, token="same", offset=17)])
    assert c.Pool([cut, target]).find(c.View(target)).choices == [c.View(cut, 0)]
    target.profile["copies"][0]["offset"] = 42
    assert len(c.Pool([cut, target]).find(c.View(target)).choices) == 3


def test_adjacent_continuity_and_remaining_positions():
    copy = dict(start=5, end=16, token="mirror", offset=0)
    target = asset(1, 1, scene="warm")
    kept = asset(2, 1, frames=(100, 200), uses=["其他"], copies=[dict(copy, start=105, end=116)])
    warm = asset(3, 2, scene="warm", copies=[copy])
    light = asset(4, 3, scene="pale")
    pool = c.Pool([target, kept, warm, light])
    assert pool.find(c.View(target), local=True).reason
    assert pool.find(c.View(target), local=True, keep=False).choices == [c.View(warm)]
    assert pool.find(c.View(target)).choices == [c.View(light)]


def test_plan_keeps_unmatched_positions_and_reserves_same_footage_once():
    a, b = asset(1, 1), asset(2, 1, frames=(100, 200))
    copy = dict(start=5, end=16, token="mirror", offset=0)
    x = asset(3, 2, copies=[copy])
    y = asset(4, 3, copies=[copy])
    results = c.plan(c.Pool([a, b, x, y]), [c.View(a), c.View(b)])
    assert results[0] == (c.View(x), None)
    assert results[1][0] is None and results[1][1]


def test_catalog_only_accepts_reviewed_intervals_and_categories():
    fields = dict(source_id=1, version=1, kind="shot", name="展示", first_shot=1, last_shot=1)
    for row in [dict(category="爆款美好妆造"), dict(category="使用演示", groups=["爆款美好妆造"]),
                dict(category="展示", speech=True, transfer=True),
                dict(category="展示", spans=[dict(start=0, end=51, name="半镜")]),
                dict(category="展示", copies=[dict(start=0, end=101, token="bad")])]:
        with pytest.raises(ValueError):
            CatalogLabel(**fields, **row).compile("x", [0, 100], lambda _: "")


def test_new_footage_only_receives_approved_visual_traits(tmp_path, monkeypatch):
    from app.services import clip_catalog as catalog

    row = CatalogLabel(source_id=1, version=1, kind="shot", name="淋球", first_shot=1, last_shot=1,
                       category="产品质地展示", transfer=True, requires=["三文鱼色"], terms=["特定口播"],
                       uses=["质地展示"], scene="yellow", copies=[dict(start=0, end=60, token="source")])
    ref = row.compile("old", [0, 100], lambda _: "0"*128)
    src = SimpleNamespace(brand_id=3, spu_id=2, content_sha256="new", work_key="work")
    bank = tmp_path / "examples.json"
    monkeypatch.setattr(catalog.actions, "examples_path", lambda *_: bank)
    monkeypatch.setattr(catalog, "media_path", lambda _: tmp_path)
    monkeypatch.setattr(catalog.actions, "samples", lambda *_: [(1, "0"*128), (2, "f"*128)])
    monkeypatch.setattr(catalog.actions, "signature", lambda images: images)
    catalog.actions.publish(bank, dict(brand_id=3, spu_id=2, catalog=[ref]))
    shots = {i: SimpleNamespace(data={"name": "未分类"}) for i in [1, 2]}
    bounds = [0, 105, 195]
    matches = catalog._labels(src, bounds, shots)
    assert len(matches) == 1 and matches[0][:4] == (1, 1, "shot", 105)
    profile = matches[0][-1]
    assert profile["uses"] == ["质地展示"]
    assert not any(profile[k] for k in ("requires", "scene", "copies", "terms"))
    # A second equally close but different label must go back to developer review.
    other = dict(ref, profile=dict(ref["profile"], name="手背试涂"))
    catalog.actions.publish(bank, dict(brand_id=3, spu_id=2, catalog=[ref, other]))
    assert not catalog._labels(src, bounds, shots)
    src.spu_id = 4
    assert not catalog._labels(src, bounds, shots)
