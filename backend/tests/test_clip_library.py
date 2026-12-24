"""No customer media or cloud calls. Exercise the actual worker, HTTP permissions and FFmpeg."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import unquote

import pytest
from sqlalchemy import select

from app import database
from app.config import settings
from app.models import (
    Brand, BrandSpu, ClipAsset, ClipGroupLabel, ClipJob, ClipLibraryImport, ClipNameAllocation,
    ClipRevision, ClipSource, Permission, Role, User, utcnow_naive,
)
from app.services import (
    clip_actions, clip_engine as engine, clip_library as lib, clip_library_jobs as jobs,
    clip_originals, clip_volcengine as volc,
)
from app.services.clip_action_names import add_library_names
from app.services.clip_library_media import Piece
from test_clip_engine import _decoded_colors, _ff, _source, ffmpeg

URL = "/api/v1/clip-lab/assets"
NAME = "抹黑眼圈_单手抹开_展示美好"


def demo(first, bounds):
    children = [dict(shot=n, start_frame=bounds[n-1], end_frame=bounds[n], name=name)
                for n, name in enumerate(["抹黑眼圈", "单手抹开_展示美好"], first)]
    item = dict(first_shot=first, last_shot=first+1, start_frame=bounds[first-1], end_frame=bounds[first+1],
                category=["使用演示", "眼下遮瑕"], name=NAME, children=children)
    add_library_names(item)
    return item


@pytest.fixture()
def scene(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "CLIP_CLEAN", False)
    db = db_session
    brand = Brand(name="原料测试", code="LIB_TEST")
    db.add(brand)
    db.flush()
    spu = BrandSpu(brand_id=brand.id, name="遮瑕液")
    db.add(spu)
    db.flush()
    uid = db.scalar(select(User.id).order_by(User.id))
    source = ClipSource(brand_id=brand.id, spu_id=spu.id, created_by=uid, original_name="样片.mp4",
                        size_bytes=111, storage_key="sample.mp4", content_sha256="a"*64,
                        work_key="index", version=3, stream_info=dict(frame_count=474, has_audio=True))
    db.add(source)
    db.flush()
    rev = ClipRevision(source_id=source.id, version=3, created_by=uid, cuts=[80, 267, 282], kind="draft")
    db.add(rev)
    db.commit()
    return source, rev


def sample(ffmpeg, tmp_path, source, rev):
    # Reuse the engine fixture's clock markers on a longer known-colour video.
    fixture = _source(ffmpeg, tmp_path, [0, 1, 2]*60, audio=True)
    path = tmp_path / source.storage_key
    _ff(ffmpeg, "-stream_loop", "2", "-i", fixture, "-vf", "setpts=N/(30*TB)", "-frames:v", "474", "-c:v", "libx264",
        "-bf", "0", "-c:a", "aac", path)
    work = tmp_path / source.work_key
    work.mkdir()
    info = engine._index(path)
    assert info["frame_count"] == 474
    (work / "index.json").write_text(json.dumps(info))
    return info


def ready(db, tmp_path, source, rev, info, shot):
    bounds = [0, *rev.cuts, info["frame_count"]]
    a, b = bounds[shot-1:shot+1] if shot else (0, bounds[-1])
    base = f"Clean/{source.id}/v{rev.version}/sample-{shot}"
    root = tmp_path / base
    root.parent.mkdir(parents=True, exist_ok=True)
    received = tmp_path / "result.mp4"
    engine._encode(tmp_path / source.storage_key, {**info, "has_audio": False}, a, b, received)
    result = volc._package(source, rev, tmp_path / source.work_key, info, a, b, shot, received, root, lambda n: None)
    db.add(ClipJob(source_id=source.id, revision_id=rev.id, created_by=source.created_by,
                   kind="mediakit", status="ready", result={**result, "root": base, "shot": shot}))
    db.commit()
    return root


def run(db):
    jobs.discover()
    assert jobs.process_one()
    db.expire_all()
    return db.scalar(select(ClipLibraryImport))


def test_search_export_reopen_retry_and_scope(scene, db_session, client, tmp_path, monkeypatch,
                                             ffmpeg, super_admin_headers, operator_headers):
    s, rev = scene
    db, h = db_session, super_admin_headers
    info = sample(ffmpeg, tmp_path, s, rev)
    bounds = [0, *rev.cuts, 474]
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [demo(3, bounds)])
    assert client.get(URL, headers=h).json()["total"] == 0
    ready(db, tmp_path, s, rev, info, 4)
    record = run(db)
    assert record.status == "ready", record.errors
    before = db.scalar(select(ClipAsset))
    assert before.display_name == "眼下_单手抹开_展示美好"
    old_file = before.slices
    ready(db, tmp_path, s, rev, info, 3)
    assert run(db).count == 3
    for term in ["单手抹开", "展示美好", "眼下", "单手 展示美好"]:
        result = client.get(URL, params={"search": term}, headers=h).json()
        assert result["total"] == 1, result
        item = result["items"][0]
        assert item["display_name"] == NAME and item["duration_ms"] == 6900
    url = f"{URL}/{item['id']}"
    detail = client.get(url, headers=h).json()
    assert detail["children"][1]["id"] == before.id
    cover = tmp_path / "first.jpg"
    cover.write_bytes(client.get(url + "/cover", headers=h).content)
    assert cover.read_bytes().startswith(b"\xff\xd8")
    assert client.get(url + "/preview", headers=h).status_code == 200
    colors = _decoded_colors(ffmpeg, tmp_path / s.storage_key)
    pixel = _ff(ffmpeg, "-i", cover, "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1")
    assert pixel.index(max(pixel)) == colors[267] != colors[274]
    for asset, title, a, b in zip([item, *detail["children"]], [NAME, "抹黑眼圈", "单手抹开_展示美好"],
                                   [267, 267, 282], [474, 282, 474]):
        path = f"{URL}/{asset['id']}/exports"
        response = client.post(path, headers=h)
        assert response.is_success, response.text[:250]
        assert unquote(response.headers["content-disposition"]).endswith(title + "_00000001.mp4")
        video = tmp_path / f"out-{a}-{b}.mp4"
        video.write_bytes(response.content)
        assert _decoded_colors(ffmpeg, video) == colors[a:b]
        out = engine._index(video)
        assert out["has_audio"] and out["duration_ms"] == round((b-a)*1000/30)
        assert client.post(path, headers=h).content == response.content
        playback = f"{URL}/{asset['id']}/playback"
        assert client.get(playback, headers=h).content == response.content
        assert client.get(playback, headers=operator_headers).status_code in (403, 404)
    root = ready(db, tmp_path, s, rev, info, None)
    missing = root / "clips/clip_00000001.mp4"
    data = missing.read_bytes()
    missing.unlink()
    assert run(db).status == "partial"
    assert record.count == 4 and db.get(ClipAsset, before.id).slices == old_file
    missing.write_bytes(data)
    assert client.post(URL+"/imports/retry", json={"ids": [record.id]}, headers=h).json() == {"queued": 1}
    assert jobs.process_one()
    db.expire_all()
    assert record.count == 5 and record.status == "ready", record.errors
    jobs.discover()
    assert not jobs.process_one()
    assert len(list(db.scalars(select(ClipNameAllocation)))) == 5
    assert client.get(url, headers=h).json()["item"]["usage_count"] == 0
    assert client.get(URL, params={"search": "%"}, headers=h).json()["total"] == 0
    missing.unlink()
    assert run(db).status == "partial"
    missing.write_bytes(data)
    assert run(db).status == "ready"
    assert len(list(db.scalars(select(ClipNameAllocation)))) == 5
    role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
    role.permissions = list(db.scalars(select(Permission).where(Permission.module == "clip_lab")))
    db.commit()
    op = operator_headers
    assert client.get(URL, headers=op).json()["total"] == 0
    assert client.get(URL+"/imports", headers=op).json() == []
    assert client.post(URL+"/imports/retry", json={"ids":[record.id]}, headers=op).status_code == 404
    for suffix in ("", "/preview", "/cover", "/related", "/candidates", "/preview?segment=0"):
        assert client.get(url + suffix, headers=op).status_code == 404
    assert client.post(URL+"/plan", headers=op, json={"ids": [item["id"]]}).status_code == 404
    assert client.post(url+"/exports", headers=op).status_code == 404
    user = db.scalar(select(User).where(User.username == "operator_test"))
    user.brands.append(db.get(Brand, s.brand_id))
    role.permissions = [p for p in role.permissions if p.code == "clip_lab:read"]
    db.commit()
    assert client.get(url, headers=op).is_success
    assert client.post(url+"/exports", headers=op).status_code == 403
    db.get(BrandSpu, s.spu_id).is_active = False
    db.commit()
    assert client.get(url+"/preview", headers=h).status_code == 404


def test_catalog_partial_groups_segments_and_reimport(scene, db_session, client, tmp_path,
                                                     monkeypatch, ffmpeg, super_admin_headers):
    from app.models import ClipAssetAction
    from scripts.clip_actions import build

    s, rev = scene
    db, h = db_session, super_admin_headers
    info = sample(ffmpeg, tmp_path, s, rev)
    ready(db, tmp_path, s, rev, info, None)
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [])
    monkeypatch.setattr(clip_actions, "samples", lambda *_: [])
    assert run(db).count == 4
    before = list(db.scalars(select(ClipAsset.id).order_by(ClipAsset.first_shot)))
    fields = dict(source_id=s.id, version=rev.version, category="彩妆演示", uses=["彩妆"])
    rows = [dict(fields, first_shot=n, last_shot=n, name="动作", kind="shot") for n in range(1, 5)]
    rows[-1].update(name="涂唇妆_转场_成妆", groups=["妆效展示"], spans=[
        dict(start=282, end=303, name="涂唇妆", uses=["唇妆"]),
        dict(start=303, end=316, name="转场"),
        dict(start=316, end=474, name="成妆", uses=["成妆"])])
    rows.append(dict(fields, first_shot=3, last_shot=4, name="动作_涂唇妆", kind="demo", end_frame=303))
    path = tmp_path / "training.json"
    path.write_text(json.dumps(dict(brand_id=s.brand_id, spu_id=s.spu_id, catalog=rows)))
    build(path, db)
    assert run(db).count == 5
    result = client.get(URL, headers=h, params={"category": "妆效展示"}).json()
    assert result["total"] == 1 and result["items"][0]["id"] == before[-1]
    group = db.scalar(select(ClipAsset).where(ClipAsset.kind == "demo"))
    assert group.slices[-1][2] == 303
    assert list(db.scalars(select(ClipAssetAction.action).where(
        ClipAssetAction.asset_id == group.id).order_by(ClipAssetAction.position))) == ["动作", "涂唇妆"]
    children = client.get(f"{URL}/{group.id}", headers=h).json()["children"]
    assert children[-1]["segment"] == 0 and children[-1]["duration_ms"] == 700
    url = f"{URL}/{before[-1]}"
    assert [i["segment"] for i in client.get(url, headers=h).json()["segments"]] == [0, 2]
    assert client.get(url + "/cover?segment=1", headers=h).status_code == 404
    cover = tmp_path / "makeup.jpg"
    cover.write_bytes(client.get(url + "/cover?segment=2", headers=h).content)
    pixel = _ff(ffmpeg, "-i", cover, "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1")
    colors = _decoded_colors(ffmpeg, tmp_path / s.storage_key)
    assert pixel.index(max(pixel)) == colors[316] != colors[282]
    assert client.get(url + "/preview?segment=1", headers=h).status_code == 404
    assert client.get(url + "/preview?segment=0", headers=h).is_success
    assert client.post(url + "/exports?segment=-1", headers=h).status_code == 404
    response = client.post(url + "/exports?segment=0", headers=h)
    assert response.is_success and "_片段1.mp4" in unquote(response.headers["content-disposition"])
    video = tmp_path / "segment.mp4"
    video.write_bytes(response.content)
    assert _decoded_colors(ffmpeg, video) == _decoded_colors(ffmpeg, tmp_path / s.storage_key)[282:303]
    assert client.get(f"{URL}/{before[0]}/candidates?keep_others=false", headers=h).json()["items"]
    assert client.post(URL + "/plan", headers=h, json={"ids": before}).json()["status"] == "unchanged"
    assert client.post(URL + "/plan", headers=h, json={"ids": [group.id, before[-1]]}).status_code == 400
    allocations = list(db.scalars(select(ClipNameAllocation)))
    build(path, db)
    assert run(db).count == 5
    assert len(list(db.scalars(select(ClipNameAllocation)))) == len(allocations) == 9


def test_lazy_claim_and_stale_publisher(scene, db_session):
    s, rev = scene
    db_session.add(ClipLibraryImport(source_id=s.id, revision_id=rev.id, fingerprint="test"))
    db_session.commit()
    with ThreadPoolExecutor(2) as pool:
        claims = [claim for claim in pool.map(lambda _: jobs._claim(), range(2)) if claim]
    assert len(claims) == 1
    record = db_session.get(ClipLibraryImport, claims[0][0])
    record.lease_until = utcnow_naive() - timedelta(seconds=1)
    db_session.commit()
    newer = jobs._claim()
    assert newer[1] == 2
    jobs._finish(claims[0], (None, s, rev, [], [], []))
    db_session.refresh(record)
    assert record.status == "processing" and record.attempt == 2


def test_two_file_portrait_cut(scene, monkeypatch):
    s, rev = scene
    s.stream_info = dict(frame_count=869)
    rev.cuts = [771, 862]
    def portrait(n, a, b, original):
        return dict(first_shot=n, last_shot=n, start_frame=a, end_frame=b, review_range=original,
                    children=[], category=[clip_actions.PORTRAIT_CATEGORY, "状态展示"], name="室内_微笑")
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [
        portrait(2, 771, 836, [771, 862]), portrait(3, 836, 869, [862, 869])])
    pieces = [Piece("a", 771, 862, "test", 1), Piece("b", 862, 869, "test", 2)]
    items = lib.entries(s, rev, [], {}, pieces, {}, [])
    assert [(e.start, e.end) for e in items] == [(771,836),(836,869)]
    assert [(a,b) for _,a,b in items[-1].slices] == [(836,862),(862,869)]
    errors = []
    assert lib.entries(s, rev, [], {}, pieces[1:], {}, errors) == [] and errors


def test_pain_terms_follow_only_the_confirmed_interval(scene, db_session, tmp_path, monkeypatch,
                                                       client, super_admin_headers):
    source, rev = scene
    bounds = [0, *rev.cuts, 474]
    groups = [demo(i, bounds) for i in (1, 3)]
    for group in groups:
        group["name"] = "抹黑眼圈_粉扑拍开_痛点展示"
        group["children"][-1]["name"] = "粉扑拍开_痛点展示"
        add_library_names(group)
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: groups)
    path = clip_actions.examples_path(source.brand_id, source.spu_id)
    path.parent.mkdir(parents=True)
    label = dict(content_sha256=source.content_sha256, start_frame=282, end_frame=474,
                 name="粉扑拍开_痛点展示", keywords=["底妆厚重", "卡纹卡粉"])
    clip_actions.publish(path, dict(brand_id=source.brand_id, spu_id=source.spu_id, examples=[],
                                    action_keywords=[label, dict(label, content_sha256="b"*64, keywords=["外片"]),
                                                     dict(label, name="展示美好", keywords=["旧名"])]))
    for _ in range(2):
        items = lib.entries(source, rev, [], {}, [Piece("whole", 0, 474, "test", None)], {}, [])
        assert lib.publish(db_session, source, rev, list(range(475)), items) == 6
        db_session.commit()
    def find(query):
        return client.get(URL, params={"search": query}, headers=super_admin_headers).json()["items"]
    assert len(find("痛点展示")) == 2
    match, = find("粉扑 卡纹卡粉 底妆厚重")
    assert (match["first_shot"], match["last_shot"]) == (3, 4)
    assert not find("外片") and not find("旧名") and not find("展示美好")
    assert len(list(db_session.scalars(select(ClipNameAllocation)))) == 6
    direct = db_session.scalar(select(ClipAsset).where(ClipAsset.first_shot == 4))
    hits = db_session.scalars(select(lib.ClipAssetSearchTerm.asset_id).filter_by(term="底妆厚重"))
    assert set(hits) == {direct.id, match["id"]}


def test_part_search_stays_within_one_part(scene, db_session, tmp_path, monkeypatch, client, super_admin_headers):
    s, rev = scene
    work = tmp_path / s.work_key
    work.mkdir()
    (work / "index.json").write_text(json.dumps(dict(time_base=[1, 30], frame_pts=list(range(474)), end_pts=474)))
    bounds = [0, *rev.cuts, 474]
    left, right = demo(1, bounds), demo(3, bounds)
    for p, point, name in [(left, "遮盖", "点涂眼下_点涂鼻翼"), (right, "防水", "涂抹额头_粉扑拍开")]:
        p.update(selling_point=point, name=name)
        for child, word in zip(p["children"], name.split("_")):
            child["name"] = word
    unit = dict(first_shot=1, last_shot=4, start_frame=0, end_frame=474,
                name=left["name"]+"_"+right["name"], category=["使用演示", "面部遮瑕"],
                parts=[left, right], children=left["children"]+right["children"])
    add_library_names(unit)
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [unit])
    items = lib.entries(s, rev, [], {}, [Piece("whole", 0, 474, "test", None)], {}, [])
    assert lib.publish(db_session, s, rev, list(range(475)), items) == 7
    db_session.commit()

    def fetch(path="", term=""):
        res = client.get(URL + path, params={"search": term}, headers=super_admin_headers)
        assert res.is_success, res.text
        return res.json()

    assert fetch(term="点涂鼻翼 防水")["total"] == 0
    for word, n in [("点涂鼻翼", 0), ("防水", 1), ("粉扑 防水", 1)]:
        parent, = fetch(term=word)["items"]
        assert parent["kind"] == "demo"
        detail = fetch(f"/{parent['id']}", word)
        assert len(detail["children"]) == 2
        hit = detail["children"][n]
        assert hit["kind"] == "part" and detail["matched_children"] == [hit["id"]]
        part = fetch(f"/{hit['id']}", word)
        assert part["matched_children"] == ([] if n else [part["children"][1]["id"]])


def test_concurrent_allocations_deletion_and_product_scope(scene, db_session):
    s, rev = scene
    second = BrandSpu(brand_id=s.brand_id, name="其他商品")
    db_session.add(second)
    db_session.flush()
    sources = []
    for n in range(6):
        source = ClipSource(brand_id=s.brand_id, spu_id=s.spu_id if n < 5 else second.id, created_by=s.created_by,
                            original_name=f"样片{n}.mp4", size_bytes=1, storage_key=str(n), content_sha256=str(n)*64,
                            version=1, stream_info=dict(frame_count=20))
        db_session.add(source)
        db_session.flush()
        revision = ClipRevision(source_id=source.id, version=1, created_by=rev.created_by, cuts=[], kind="draft")
        db_session.add(revision)
        db_session.flush()
        sources.append((source.id, revision.id))
    db_session.commit()

    def ingest(n):
        sid, rid = sources[n]
        with database.SessionLocal.begin() as db:
            item = lib.Entry("shot", 1, 1, 0, 20, dict(name=NAME, category=["使用演示"]), False,
                             [(Piece(f"clip-{n}", 0, 20, "test", None), 0, 20)])
            return lib.publish(db, db.get(ClipSource, sid), db.get(ClipRevision, rid), list(range(21)), [item])

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(ingest, [0, 1, 2, 3, 0, 5])) == [1]*6
    asset = db_session.scalar(select(ClipAsset).where(ClipAsset.source_id == sources[0][0]))
    asset.deleted_at = utcnow_naive()
    db_session.commit()
    assert ingest(0) == 0
    assert ingest(4) == 1
    for product, expected in [(s.spu_id, [1, 2, 3, 4, 5]), (second.id, [1])]:
        assert sorted(db_session.scalars(select(ClipNameAllocation.serial)
                                         .where(ClipNameAllocation.spu_id == product))) == expected


def test_original_reuses_media_and_invalidated_label_retires_it(
        scene, db_session, tmp_path, ffmpeg, client, super_admin_headers):
    s, rev = scene
    db = db_session
    info = sample(ffmpeg, tmp_path, s, rev)
    db.add(ClipGroupLabel(source_id=s.id, revision_id=rev.id, start_frame=282, end_frame=474,
                          category="one_take", created_by=s.created_by))
    db.commit()
    item, = clip_originals.ranges(db, s, rev)
    path = clip_originals.asset_path(s, item)
    path.parent.mkdir(parents=True)
    engine._encode(tmp_path / s.storage_key, info, 282, 474, path)
    assert run(db).count == 1
    original = db.scalar(select(ClipAsset))
    slices = original.slices
    assert original.kind == "one_take" and original.first_shot == 4
    for version, cuts in [(4, [267, 282]), (5, [267, 282, 360])]:
        s.version = version
        db.add(ClipRevision(source_id=s.id, version=version, created_by=s.created_by, cuts=cuts, kind="draft"))
        db.commit()
        jobs.discover()
        while jobs.process_one():
            pass
        db.expire_all()
        assert list(db.scalars(select(ClipAsset))) == [original]
        assert original.slices == slices and original.first_shot == 3
        assert original.active == (version == 4)
    assert client.get(URL, headers=super_admin_headers).json()["total"] == 0
    assert client.post(f"{URL}/{original.id}/exports", headers=super_admin_headers).content == path.read_bytes()


def test_short_fragments_are_indexed_but_not_exported(
        scene, db_session, client, tmp_path, monkeypatch, ffmpeg, super_admin_headers):
    s, rev = scene
    rev.cuts = [84, 86, 150, 151, 210, 213, 217]
    bounds = [0, *rev.cuts, 474]
    info = sample(ffmpeg, tmp_path, s, rev)
    children = [dict(shot=i, start_frame=a, end_frame=b, name="展示美好")
                for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1)]
    unit = dict(first_shot=1, last_shot=8, start_frame=0, end_frame=474,
                name="展示美好", category=["使用演示", "眼下遮瑕"], children=children)
    add_library_names(unit)
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [unit])
    ready(db_session, tmp_path, s, rev, info, None)
    record = run(db_session)
    assert record.status == "ready" and record.count == 9, record.errors
    h = super_admin_headers
    item, = client.get(URL, headers=h).json()["items"]
    group = f"{URL}/{item['id']}"
    parts = client.get(group, headers=h).json()["children"]
    assert [p["first_shot"] for p in parts if p["kind"] == "fragment"] == [2, 4, 6]
    for n in [2, 4, 6, 7]:
        res = client.post(f"{URL}/{parts[n-1]['id']}/exports", headers=h)
        assert res.status_code == (200 if n == 7 else 409)
    res = client.post(group+"/exports", headers=h)
    assert res.is_success, res.text[:200]
    output = tmp_path / "group.mp4"
    output.write_bytes(res.content)
    expected = _decoded_colors(ffmpeg, tmp_path / s.storage_key)
    assert _decoded_colors(ffmpeg, output) == expected[:84]+expected[86:150]+expected[151:210]+expected[213:]
    assert engine._index(output)["duration_ms"] == item["duration_ms"] == 15600


def test_public_portraits_only_confirmed_relations(scene, db_session, monkeypatch, client, super_admin_headers):
    from app.services import clip_portraits
    s, rev = scene
    bounds = [0, *rev.cuts, 474]
    units = []
    for n, origin in enumerate(["creator-001", "creator-004", "creator-001", None], 1):
        units.append(dict(first_shot=n, last_shot=n, start_frame=bounds[n-1], end_frame=bounds[n],
                          name="室内_微笑", category=["爆款美好妆造", "状态展示"], children=[],
                          family_key=f"scene-{n}", origin_key=origin,
                          origin_candidates=[] if origin else ["creator-001"]))
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: units)
    monkeypatch.setattr(clip_portraits, "material_units", lambda *_: units)
    monkeypatch.setattr(clip_portraits, "read_times", lambda _: list(range(474)))
    s.stream_info = {**s.stream_info, "duration_ms": 474}
    rows = lib.entries(s, rev, [], {}, [Piece("clean", 0, 474, "test", None)], {}, [])
    lib.publish(db_session, s, rev, list(range(475)), rows)
    db_session.commit()
    h = super_admin_headers
    a, b, c, candidate = client.get(URL, params={"category": "爆款美好妆造"}, headers=h).json()["items"]
    assert "origin_key" not in a and "family_key" not in a
    for target, alternative in [(a, b), (b, a)]:
        path = f"{URL}/{target['id']}/related"
        direct = client.get(path, headers=h, params={"keep_others": False}).json()
        assert direct["alternatives"][0][0] == alternative
        assert direct["same_origin"] == ([c] if target == a else [])
        assert client.get(path, headers=h).json()["alternatives"] == []
    path = f"{URL}/{candidate['id']}/related"
    assert client.get(path, headers=h, params={"keep_others": False}).json() == {
        "same_origin": [], "alternatives": []}
