"""Real HTTP, independent worker sessions and local files, isolated per test."""
from datetime import timedelta
from io import BytesIO
import json
import subprocess
import zipfile
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import clip_worker
from app.config import settings
from app.models import (
    Brand, BrandSpu, ClipJob, ClipRevision, ClipSource, Permission, Role, User, utcnow_naive,
)
from app.services import clip_engine
from app.services.clip_lab_storage import CHUNK_SIZE, media_path

BASE = "/api/v1/clip-lab"


@pytest.fixture()
def product(db_session, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    brand = Brand(name="实拍测试品牌", code="CLIP_TEST")
    db_session.add(brand)
    db_session.flush()
    spu = BrandSpu(brand_id=brand.id, name="遮瑕液")
    db_session.add(spu)
    db_session.commit()
    return {"brand_id": brand.id, "spu_id": spu.id}


@pytest.fixture()
def fake_engine(monkeypatch):
    def analyze(source, work, *, progress):
        assert source.read_bytes()
        progress(25)
        (work / "preview.mp4").write_bytes(b"preview")
        (work / "cover.jpg").write_bytes(b"cover")
        (work / "index.json").write_text(
            json.dumps({"frame_times_ms": [n * 1000 / 30 for n in range(30)]}), encoding="utf-8"
        )
        return dict(width=100, height=100, fps=30.0, frame_count=30, duration_ms=1000,
                    has_audio=True, cuts=[10, 12, 22], engine="fixture")

    def export(source, work, cuts, directory, *, progress):
        progress(50)
        files = []
        for start, end in zip([0, *cuts], [*cuts, 30]):
            if end - start >= 4:
                path = directory / f"{start}.mp4"
                path.write_bytes(bytes(range(start, end)))
                files.append(path)
        return files

    monkeypatch.setattr(clip_engine, "analyze", analyze)
    monkeypatch.setattr(clip_worker, "ensure_thumbnails", lambda work, cuts: None)
    monkeypatch.setattr(clip_engine, "frame_jpeg", lambda source, work, n: bytes([n]))
    monkeypatch.setattr(clip_engine, "export_clips", export)


def begin(client, headers, product, data, batch=None):
    response = client.post(f"{BASE}/uploads", headers=headers, json={
        **product, "filename": "测试_1.mp4", "size_bytes": len(data), "batch_id": batch or uuid4().hex,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["received"] == [] and body["chunk_size"] == 4 * 1024 * 1024
    return f"{BASE}/uploads/{body['upload_id']}"


def part(client, headers, path, n, data):
    return client.put(f"{path}/parts/{n}", headers=headers, files={"file": ("part", data)})


def upload(client, headers, product, data=b"fixture", batch=None):
    path = begin(client, headers, product, data, batch)
    for n, start in enumerate(range(0, len(data), CHUNK_SIZE)):
        assert part(client, headers, path, n, data[start:start + CHUNK_SIZE]).json()["ok"]
    response = client.post(f"{path}/complete", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_part_resume_and_product_dedup(client, super_admin_headers, product, db_session):
    h = super_admin_headers
    data = b"x" * CHUNK_SIZE + b"end"
    path = begin(client, h, product, data)
    assert part(client, h, path, 2, b"end").status_code == 400
    assert part(client, h, path, 1, b"short").status_code == 400
    assert part(client, h, path, 1, b"end").status_code == 200
    assert part(client, h, path, 1, b"end").status_code == 200
    assert part(client, h, path, 1, b"bad").status_code == 409
    assert client.get(path, headers=h).json()["received"] == [1]
    assert client.post(f"{path}/complete", headers=h).status_code == 409
    assert part(client, h, path, 0, data[:-3]).status_code == 200
    result = client.post(f"{path}/complete", headers=h).json()
    assert result["duplicate"] is False
    assert client.post(f"{path}/complete", headers=h).json() == result
    assert part(client, h, path, 1, b"end").status_code == 409
    batch = uuid4().hex
    assert upload(client, h, product, data, batch) == {**result, "duplicate": True}
    filters = client.get(f"{BASE}/filters", headers=h).json()
    assert len(filters["creators"]) == 1
    assert len(filters["batches"]) == 2
    assert filters["batches"][0]["id"] == batch and filters["batches"][0]["count"] == 1
    params = dict(batch_id=batch, search="_1", status="queued", **product)
    page = client.get(f"{BASE}/sources", params=params, headers=h).json()
    assert page["total"] == 1
    assert page["items"][0]["segment_count"] == 0
    assert "frame_times_ms" not in page["items"][0]
    assert client.get(f"{BASE}/sources", params={"search": "%"}, headers=h).json()["total"] == 0
    source = db_session.get(ClipSource, result["source_id"])
    assert media_path(source.storage_key).read_bytes() == data
    assert len(list(db_session.scalars(select(ClipJob)))) == 1
    other = BrandSpu(brand_id=product["brand_id"], name="遮瑕膏")
    db_session.add(other)
    db_session.commit()
    assert not upload(client, h, {**product, "spu_id": other.id}, data)["duplicate"]


def test_detail_revisions_export_version(client, super_admin_headers, product, fake_engine, monkeypatch):
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    url = f"{BASE}/sources/{sid}"
    assert client.get(f"{url}/preview", headers=h).status_code == 409
    assert clip_worker.process_one()
    assert not clip_worker.process_one()
    details = client.get(url, headers=h).json()
    assert details["status"] == "ready" and details["version"] == 1
    assert details["progress"] == 100 and details["segment_count"] == 4
    assert details["confirmed_cuts"] is None
    assert details["original_cuts"] == details["cuts"] == [10, 12, 22]
    assert len(details["frame_times_ms"]) == 30
    assert client.get(f"{url}/cover", headers=h).content == b"cover"
    assert client.get(f"{url}/preview", headers=h).content == b"preview"
    assert client.get(f"{url}/frames/29", headers=h).content == bytes([29])
    assert client.get(f"{url}/frames/30", headers=h).status_code == 400

    def save(version, cuts, confirm=False):
        return client.patch(f"{url}/cuts", headers=h,
                            json={"version": version, "cuts": cuts, "confirm": confirm})

    for invalid in ([0], [30], [2, 2], [5, 3], [1.5], [True]):
        assert save(1, invalid).status_code == 422
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert save(1, [1]).status_code == 403
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    confirmed = save(1, [], True).json()
    assert confirmed["confirmed"] and confirmed["confirmed_cuts"] == []
    assert save(1, [11]).status_code == 409
    draft = save(2, [9, 11]).json()
    assert draft["version"] == 3 and not draft["confirmed"]
    assert draft["confirmed_cuts"] == [] and draft["original_cuts"] == [10, 12, 22]
    assert client.get(url, headers=h).json()["cuts"] == [9, 11]
    assert client.post(f"{url}/exports", headers=h, json={"version": 2}).status_code == 409
    job = client.post(f"{url}/exports", headers=h, json={"version": 3}).json()
    export = f"{BASE}/exports/{job['id']}"
    assert client.post(f"{url}/exports", headers=h, json={"version": 3}).json() == job
    assert client.get(f"{export}/download", headers=h).status_code == 409
    assert save(3, [10], True).json()["version"] == 4
    assert clip_worker.process_one()
    assert client.get(export, headers=h).json()["status"] == "ready"
    with zipfile.ZipFile(BytesIO(client.get(f"{export}/download", headers=h).content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["version"] == 3 and manifest["cuts"] == [9, 11]
        assert manifest["segments"][1]["excluded"]
        assert archive.read("clip_00000001.mp4") == bytes(range(9))
        assert archive.read("clip_00000003.mp4") == bytes(range(11, 30))
        assert len(archive.namelist()) == 3


def test_failed_retry_reclaim_and_stale_worker(client, super_admin_headers, product,
                                              fake_engine, db_session, monkeypatch):
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    url = f"{BASE}/sources/{sid}"

    def broken(*args, **kwargs):
        raise FileNotFoundError("private file path")

    with monkeypatch.context() as patch:
        patch.setattr(clip_engine, "analyze", broken)
        assert clip_worker.process_one()
    failed = client.get(url, headers=h).json()
    assert failed["status"] == "failed" and "private" not in failed["error"]
    assert client.post(f"{url}/retry", headers=h).json()["status"] == "queued"
    assert client.post(f"{url}/retry", headers=h).status_code == 409
    job_id, stale_attempt = clip_worker._claim()
    assert not clip_worker.process_one()
    clip_worker._heartbeat(job_id, stale_attempt, 65)
    assert client.get(url, headers=h).json()["progress"] == 65
    job = db_session.get(ClipJob, job_id)
    job.lease_until = utcnow_naive() - timedelta(seconds=1)
    db_session.commit()
    assert clip_worker.process_one()
    clip_worker._publish(job_id, stale_attempt, {})
    assert client.get(url, headers=h).json()["status"] == "ready"
    assert len(list(db_session.scalars(select(ClipRevision)))) == 1
    assert client.post(f"{url}/retry", headers=h).status_code == 409


def test_brand_permissions_and_soft_delete(client, super_admin_headers, product, fake_engine,
                                           db_session, operator_headers, viewer_headers):
    h = super_admin_headers
    url = f"{BASE}/sources"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=viewer_headers).status_code == 403
    assert client.post(f"{BASE}/uploads", headers=h, json={
        **product, "filename": "../bad.mp4", "size_bytes": 1, "batch_id": uuid4().hex
    }).status_code == 422
    sid = upload(client, h, product)["source_id"]
    pending = begin(client, h, product, b"more")
    assert clip_worker.process_one()
    job_id = client.post(f"{url}/{sid}/exports", headers=h, json={"version": 1}).json()["id"]
    assert clip_worker.process_one()
    role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    role.permissions = list(db_session.scalars(select(Permission).where(Permission.module == "clip_lab")))
    db_session.commit()
    op = operator_headers
    assert client.get(url, headers=op).json()["total"] == 0
    assert client.get(url, headers=op, params=product).status_code == 403
    for tail in ("", "/cover", "/preview", "/frames/0", "/recommendations", "/thumbnails", "/thumbnails/0",
                 "/script", "/script/tracks/vocals", "/originals", "/originals/1/0/10",
                 "/portrait-replacements/1/1"):
        assert client.get(f"{url}/{sid}{tail}", headers=op).status_code == 404
    for tail in ("", "/download"):
        assert client.get(f"{BASE}/exports/{job_id}{tail}", headers=op).status_code == 404
    user = db_session.scalar(select(User).where(User.username == "operator_test"))
    user.brands.append(db_session.get(Brand, product["brand_id"]))
    db_session.commit()
    assert client.get(url, headers=op).json()["total"] == 1
    assert client.get(pending, headers=op).status_code == 404
    assert client.get(f"{url}/{sid}/cover", headers=op).status_code == 200
    assert client.post(f"{url}/{sid}/recommendations", headers=op, json={"version": 1}).status_code == 403
    role.permissions = [p for p in role.permissions if p.code == "clip_lab:read"]
    db_session.commit()
    assert client.get(f"{BASE}/exports/{job_id}/download", headers=op).status_code == 403
    assert client.get(f"{url}/{sid}/originals/1/0/10", headers=op).status_code == 403
    assert client.get(f"{url}/{sid}/portrait-replacements/1/1", headers=op).status_code == 403
    assert client.patch(f"{url}/{sid}/one-take", headers=op, json={
        "version": 1, "start_frame": 0, "end_frame": 10, "enabled": True,
    }).status_code == 403
    assert client.patch(f"{url}/{sid}/cuts", headers=op, json={
        "version": 1, "confirm": True, "cuts": []}).status_code == 403
    db_session.get(ClipSource, sid).deleted_at = utcnow_naive()
    db_session.commit()
    assert client.get(url, headers=h).json()["total"] == 0
    assert client.get(f"{BASE}/exports/{job_id}/download", headers=h).status_code == 404
    assert client.get(f"{BASE}/filters", headers=h).json() == {"creators": [], "batches": []}


def test_script_queue_permissions_edit_reopen_and_restore(
    client, super_admin_headers, product, fake_engine, monkeypatch,
):
    from app.services import clip_script

    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", True)
    sid = upload(client, h, product)["source_id"]
    base = f"{BASE}/sources/{sid}"
    path = base + "/script"
    assert clip_worker.process_one()
    clip_worker.backfill_scripts()
    assert client.get(path, headers=h).json()["status"] == "queued"
    assert client.get(path + "/tracks/music", headers=h).status_code == 404
    monkeypatch.setattr(clip_script, "analyze", lambda *_: (_ for _ in ()).throw(ValueError("本地识别失败")))
    assert clip_worker.process_one()
    assert client.get(path, headers=h).json()["status"] == "failed"
    assert client.post(path + "/retry", headers=h).status_code == 200

    def recognize(work, times, has_audio, progress, terms):
        folder = work / clip_script.ENGINE
        folder.mkdir()
        (folder / "vocals.m4a").write_bytes(b"voice")
        return dict(revision=1, separated=True, ocr=True, lines=[
            dict(start_ms=20, end_ms=910, text="第一句", origin="audio")])

    monkeypatch.setattr(clip_script, "analyze", recognize)
    assert clip_worker.process_one() and not clip_worker.process_one()
    data = client.get(path, headers=h).json()
    assert client.get(path + "/tracks/vocals", headers=h).content == b"voice"
    assert client.get(path + "/tracks/other", headers=h).status_code == 422
    edit = dict(job_id=data["job_id"], revision=1, index=0, text="改文案")
    assert client.patch(path, headers=h, json=edit).json()["lines"][0]["edit"] == "改文案"
    assert client.patch(path, headers=h, json=edit).status_code == 409
    assert client.patch(base + "/cuts", headers=h, json={"version": 1, "cuts": [9, 22], "confirm": False}).is_success
    line, = client.get(path, headers=h).json()["lines"]
    assert (line["start_ms"], line["end_ms"], line["text"], line["edit"]) == (20, 910, "第一句", "改文案")
    restored = client.patch(path, headers=h, json={**edit, "revision": 2, "text": None})
    assert restored.json()["lines"][0]["edit"] is None
    assert client.post(path + "/retry", headers=h).status_code == 409
    assert not clip_worker.process_one()


def test_recheck_speech_preserves_indices_and_rejects_concurrent_edits(
    client, super_admin_headers, product, fake_engine, monkeypatch,
):
    from app.services import clip_script, clip_speech
    from scripts.clip_recheck_speech import recheck

    monkeypatch.setattr(settings, "CLIP_SCRIPTS", True)
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    path = f"{BASE}/sources/{sid}/script"
    lines = [
        dict(start_ms=0, end_ms=300, text="展示", origin="screen"),
        dict(start_ms=300, end_ms=600, text="歌词", origin="audio"),
        dict(start_ms=600, end_ms=900, text="引导语", origin="confirmed", edit="用户文稿"),
    ]
    monkeypatch.setattr(clip_script, "analyze", lambda *_: dict(revision=1, separated=False, lines=lines))
    assert clip_worker.process_one() and clip_worker.process_one()

    def review(work, folder, result):
        return {**result, "lines": [{**l, "is_speech": i == 2} for i, l in enumerate(result["lines"])]}

    monkeypatch.setattr(clip_speech, "review", review)
    assert recheck(sid) == (1, 2)
    assert recheck(sid) == (1, 2)
    data = client.get(path, headers=h).json()
    assert [l["is_speech"] for l in data["lines"]] == [False, False, True]
    assert data["lines"][2]["edit"] == "用户文稿"

    def conflict(*args):
        payload = dict(job_id=data["job_id"], revision=2, index=2, text="另一窗口编辑")
        assert client.patch(path, headers=h, json=payload).is_success
        return {**review(*args), "speech_filter": "new-version"}

    monkeypatch.setattr(clip_speech, "review", conflict)
    with pytest.raises(RuntimeError, match="文稿已更新"):
        recheck(sid)
    assert client.get(path, headers=h).json()["lines"][2]["edit"] == "另一窗口编辑"


def test_action_names_are_private_even_when_speech_is_disabled(
    client, super_admin_headers, product, fake_engine, monkeypatch,
):
    from app.api.v1 import clip_lab

    monkeypatch.setattr(settings, "CLIP_RECOMMENDATIONS", False)
    sid = upload(client, super_admin_headers, product)["source_id"]
    assert clip_worker.process_one()
    span = dict(start_frame=12, end_frame=30, first_shot=3, last_shot=4)
    monkeypatch.setattr(clip_lab, "material_groups", lambda *args: [
        dict(**span, name="车内_侧脸远望_闭眼睁眼", category=["爆款美好妆造", "状态展示"],
             family_key="car", origin_key="original-A", children=[{"distance": 0}])
    ])
    result = client.get(f"{BASE}/sources/{sid}/recommendations", headers=super_admin_headers).json()
    assert result["status"] == "disabled" and result["actions"] == [span]

    full = dict(start_frame=0, end_frame=30, first_shot=1, last_shot=4)
    parts = [dict(start_frame=0, end_frame=12, first_shot=1, last_shot=2), span]
    monkeypatch.setattr(clip_lab, "material_groups", lambda *args: [
        dict(**full, name="连续演示", display_name="整组短名", search_terms=["遮盖", "防水"], children=[], parts=[
            dict(**p, name="内部动作", display_name="短名", origin_candidates=["original-A"],
                 search_terms=[point], selling_point=point,
                 children=[{"distance": 4}]) for p, point in zip(parts, ["遮盖", "防水"])
        ])
    ])
    result = client.get(f"{BASE}/sources/{sid}/recommendations", headers=super_admin_headers).json()
    assert result["actions"] == [dict(**full, parts=parts)]


def test_private_portrait_search_keeps_groups_and_uses_effective_frames(
    client, super_admin_headers, product, fake_engine, monkeypatch, db_session,
):
    from app.services import clip_portraits

    h = super_admin_headers
    sid, donor = [upload(client, h, product, data=data)["source_id"] for data in (b"target", b"donor")]
    assert clip_worker.process_one() and clip_worker.process_one()
    base = f"{BASE}/sources/{sid}"
    path = base + "/portrait-replacements/1/"

    def row(first, last, start, end, key):
        return dict(first_shot=first, last_shot=last, start_frame=start, end_frame=end,
                    name="室内_微笑", family_key=key, origin_key=key, category=["爆款美好妆造", "状态展示"])

    def units(source, revision, barriers):
        if source.id == sid:
            return [row(1, 2, 0, 12, "A"), row(3, 3, 12, 22, "B"), row(4, 4, 22, 30, "C")]
        return [row(1, 1, 0, 8, "B"), row(2, 2, 8, 12, "D"), dict(category=["使用演示", "眼下遮瑕"])]

    monkeypatch.setattr(clip_portraits, "material_units", units)
    assert client.patch(base + "/one-take", headers=h, json={
        "version": 1, "start_frame": 22, "end_frame": 30, "enabled": True,
    }).is_success
    assert client.get(path + "4", headers=h).status_code == 404
    assert client.get(base + "/portrait-replacements/2/1", headers=h).status_code == 409
    result = client.get(path + "2", headers=h).json()
    assert client.get(path + "1", headers=h).json() == result
    assert result["target"]["duration_ms"] == 400 and result["target"]["last_shot"] == 2
    item, = result["alternatives"]
    assert item["preferred"]["source_id"] == donor and item["preferred"]["duration_ms"] == 133
    assert [i["reason"] for i in result["withheld"]] == ["already_used", "already_used"]
    isolated = client.get(path + "2?keep_others=false", headers=h).json()
    assert [i["preferred"]["origin_key"] for i in isolated["alternatives"]] == ["B", "D"]
    assert isolated["alternatives"][0]["other_edits"][0]["source_id"] == donor
    db_session.get(ClipSource, donor).deleted_at = utcnow_naive()
    db_session.commit()
    assert not client.get(path + "1", headers=h).json()["alternatives"]
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.get(path + "1", headers=h).status_code == 403


def test_thumbnail_backfill_uses_saved_cuts_without_reanalysis(client, super_admin_headers, product,
                                                              fake_engine, monkeypatch):
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    base = f"{BASE}/sources/{sid}"
    assert clip_worker.process_one()
    assert client.get(base + "/thumbnails", headers=h).json() is None
    saved = client.patch(base + "/cuts", headers=h, json={
        "version": 1, "cuts": [11, 20], "confirm": True,
    }).json()
    seen = []
    monkeypatch.setattr(clip_worker, "ensure_thumbnails", lambda work, cuts: seen.append(cuts))
    assert list(clip_worker._thumbnail_backlog()) == [True]
    assert seen == [[11, 20]]
    assert client.get(base, headers=h).json() == saved
    assert not clip_worker.process_one()


def test_recommendation_jobs_labels_and_revisions(client, super_admin_headers, product, fake_engine,
                                                  db_session, monkeypatch):
    from app.services import clip_groups

    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_RECOMMENDATIONS", True)
    old_analyze = clip_engine.analyze

    def analyze(*args, **kwargs):
        return {**old_analyze(*args, **kwargs), "duration_ms": 12000}

    def groups(preview, cuts, times, progress):
        assert preview.is_file() and times[-1] == 12000
        progress(60)
        return {"speech": True, "groups": [dict(
            start_frame=0, end_frame=30, signature="a5" * 32, lengths=[10, 2, 10, 8],
            duration_ms=12000, speech_ratio=0.98, cues=["个人体验口播"],
            start_score=None, end_score=None, start_check=None, end_check=None, inner_score=0.81,
            opening="分享", closing="试一下",
        )]}

    monkeypatch.setattr(clip_engine, "analyze", analyze)
    monkeypatch.setattr(clip_groups, "analyze", groups)
    sid = upload(client, h, product)["source_id"]
    base = f"{BASE}/sources/{sid}"
    url = base + "/recommendations"
    assert client.get(url, headers=h).status_code == 409
    assert clip_worker.process_one()
    assert client.get(url, headers=h).json()["status"] == "queued"
    clip_worker.backfill_groups()
    assert client.post(url, headers=h, json={"version": 1}).json()["status"] == "queued"
    assert clip_worker.process_one()
    monkeypatch.setattr(clip_worker.clip_originals, "publish", lambda s, r, snapshot, progress: snapshot)
    assert clip_worker.process_one() and not clip_worker.process_one()
    result = client.get(url, headers=h).json()["groups"][0]
    assert result["category"] is None and "signature" not in result and not result["matches"]
    label = {"version": 1, "start_frame": 0, "end_frame": 30, "category": "creator", "person": "甲"}
    assert client.get(base + "/originals", headers=h).json()[0]["kind"] == "kol"
    assert client.patch(base + "/one-take", headers=h, json={
        "version": 1, "start_frame": 0, "end_frame": 10, "enabled": True,
    }).status_code == 409
    assert client.patch(url + "/label", headers=h, json={**label, "category": "exclude"}).is_success
    assert client.get(base + "/originals", headers=h).json() == []
    response = client.patch(url + "/label", headers=h, json=label)
    assert response.json()["groups"][0]["category"] == "creator"
    assert client.patch(url + "/label", headers=h, json={**label, "end_frame": 22}).status_code == 409
    assert client.patch(base + "/cuts", headers=h, json={"version": 1, "confirm": False,
                                                         "cuts": [10, 22]}).status_code == 200
    assert client.patch(url + "/label", headers=h, json=label).status_code == 409
    changed = client.get(url, headers=h).json()
    assert changed["stale"] and changed["groups"][0]["last_shot"] == 3
    assert changed["groups"][0]["person"] == "甲"
    assert client.get(base + "/originals", headers=h).json()[0]["last_shot"] == 3
    while clip_worker.process_one():
        pass
    other = upload(client, h, product, b"other")["source_id"]
    assert clip_worker.process_one() and clip_worker.process_one()
    assert clip_worker.process_one()
    assert client.get(url, headers=h).json()["groups"][0]["matches"][0]["source_id"] == other
    db_session.get(ClipSource, other).deleted_at = utcnow_naive()
    db_session.commit()
    assert not client.get(url, headers=h).json()["groups"][0]["matches"]
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.patch(url + "/label", headers=h, json={**label, "version": 2}).status_code == 403
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    assert client.post(url, headers=h, json={"version": 2}).json()["status"] == "queued"
    monkeypatch.setattr(clip_groups, "analyze", lambda *args: (_ for _ in ()).throw(ValueError("缺少模型")))
    assert clip_worker.process_one()
    assert client.get(url, headers=h).json()["status"] == "failed"
    assert client.get(base, headers=h).json()["status"] == "ready"
    assert client.get(base, headers=h).json()["version"] == 2
    assert client.get(base + "/preview", headers=h).status_code == 200


def test_real_video_import_correct_reopen_and_export(client, super_admin_headers, product, tmp_path):
    try:
        ffmpeg = clip_engine._tool("ffmpeg")
        clip_engine._tool("ffprobe")
    except clip_engine.ClipEngineError:
        pytest.skip("Requires FFmpeg and FFprobe")
    movie = tmp_path / "known.mp4"
    frames = b"".join(bytes(rgb) * (64 * 96 * length) for rgb, length in [
        ((245, 0, 0), 36), ((0, 245, 0), 48), ((0, 0, 245), 96)])
    subprocess.run([
        ffmpeg, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "64x96",
        "-framerate", "30", "-i", "pipe:0", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:a", "aac", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(movie)
    ], input=frames, check=True, capture_output=True, timeout=30)
    h = super_admin_headers
    sid = upload(client, h, product, movie.read_bytes())["source_id"]
    url = f"{BASE}/sources/{sid}"
    assert clip_worker.process_one()
    report = client.get(url, headers=h).json()
    assert report["status"] == "ready", report["error"]
    assert report["has_audio"] and report["frame_count"] == 180
    assert report["cuts"] == [36, 84]
    sheets = client.get(f"{url}/thumbnails", headers=h)
    assert sheets.json()["frames"] == [0, 17, 36, 59, 84, 131]
    assert "private" in sheets.headers["cache-control"]
    assert client.get(f"{url}/thumbnails/0", headers=h).content.startswith(b"\xff\xd8")
    assert client.get(f"{url}/thumbnails/1", headers=h).status_code == 404
    for n in (83, 84):
        assert client.get(f"{url}/frames/{n}", headers=h).content.startswith(bytes([255, 216]))
    for version, end in ((1, 85), (2, 84)):
        assert client.patch(f"{url}/cuts", headers=h, json={
            "version": version, "confirm": version == 2, "cuts": [36, end]}).status_code == 200
    assert client.get(url, headers=h).json()["confirmed_cuts"] == [36, 84]
    job = client.post(f"{url}/exports", headers=h, json={"version": 3}).json()
    assert clip_worker.process_one()
    cached = client.post(f"{url}/exports", headers=h, json={"version": 3}).json()
    assert cached["id"] == job["id"] and cached["status"] == "ready"
    exported = client.get(f"{BASE}/exports/{job['id']}/download", headers=h)
    assert exported.status_code == 200
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["has_audio"] and manifest["version"] == 3
        assert manifest["segments"][1]["end_frame"] == manifest["segments"][2]["start_frame"] == 84
        for pos, count in enumerate([36, 48, 96]):
            clip = tmp_path / f"check-{pos}.mp4"
            clip.write_bytes(archive.read(manifest["segments"][pos]["file"]))
            raw = subprocess.check_output([
                ffmpeg, "-v", "error", "-i", str(clip), "-an", "-pix_fmt", "rgb24",
                "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
            ], timeout=30)
            assert len(raw) == count * 64 * 96 * 3
            assert min(raw[pos::64 * 96 * 3]) > 220


@pytest.fixture()
def mock_volc(monkeypatch):
    from app.services import clip_volcengine as volc

    monkeypatch.setattr(settings, "CLIP_CLEAN", True)
    calls = []

    def remote(key, url, body=None):
        calls.append((key, url, body))
        if key == "demo-ark-key" and url == volc.ARK_MODELS and body is None:
            return {"data": [{"id": "doubao-seed-2-0-lite-260215"}]}
        if key == "demo-media-key" and url == volc.MEDIA + "/tools-sync/request-media-upload-url" and body == {}:
            return {"success": True, "result": {"file_id": "test", "method": "PUT",
                                                "upload_url": "https://test.volcvod.com/signed"}}
        raise volc.CloudError("密钥无效")

    monkeypatch.setattr(volc, "_call", remote)
    monkeypatch.setattr(volc, "transfer", lambda *_a, **_kw: pytest.fail("No media during setup"))
    return calls


def test_originals_follow_exact_frames_and_protect_cloud_uploads(
        client, super_admin_headers, product, db_session, fake_engine, mock_volc, monkeypatch):
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    base = f"{BASE}/sources/{sid}"
    label = {"version": 1, "start_frame": 22, "end_frame": 30, "enabled": True}
    assert not client.get(base + "/recommendations", headers=h).json()["one_takes"]
    assert client.patch(base + "/one-take", headers=h, json={**label, "start_frame": 10}).status_code == 409
    result = client.patch(base + "/one-take", headers=h, json=label).json()
    assert result["one_takes"] == [dict(first_shot=4, last_shot=4, start_frame=22, end_frame=30)]
    assert client.patch(base + "/one-take", headers=h, json=label).is_success
    jobs = db_session.scalars(select(ClipJob).filter_by(source_id=sid, kind="originals")).all()
    assert len(jobs) == 1 and jobs[0].result["keep_original"]
    assert not client.get(base + "/originals", headers=h).json()[0]["ready"]
    assert client.put(BASE + "/volcengine/keys/mediakit", headers=h, json={"key": "demo-media-key"}).is_success
    body = {"version": 1, "shot": 4, "consent": "upload-to-mediakit"}
    assert client.post(base + "/clean", headers=h, json=body).status_code == 409
    cloud = client.post(base + "/clean", headers=h, json={**body, "shot": None}).json()
    assert db_session.get(ClipJob, cloud["id"]).result["protected"] == [[22, 30]]
    for version, cuts, expected in [(1, [12, 22], [3]), (2, [12, 22, 27], []), (3, [12, 22], [3])]:
        assert client.patch(base + "/cuts", headers=h, json={
            "version": version, "cuts": cuts, "confirm": True,
        }).is_success
        assert [s["first_shot"] for s in client.get(base + "/originals", headers=h).json()] == expected
    assert client.patch(base + "/one-take", headers=h, json=label).status_code == 409
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.patch(base + "/one-take", headers=h, json={**label, "version": 4}).status_code == 403


def test_whole_segment_library_and_replacement_export(client, super_admin_headers, product, tmp_path):
    try:
        ffmpeg = clip_engine._tool("ffmpeg")
        clip_engine._tool("ffprobe")
    except clip_engine.ClipEngineError:
        pytest.skip("Requires FFmpeg and FFprobe")
    h = super_admin_headers
    sources = []
    for i, (color, tone, cuts) in enumerate([("red", 400, [15, 45]), ("blue", 1000, [15, 30])]):
        movie = tmp_path / f"source-{i}.mp4"
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"color={color}:size=64x96:r=30:d=2",
            "-f", "lavfi", "-i", f"sine=frequency={tone}:duration=2", "-c:a", "aac",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(movie),
        ], check=True, timeout=30)
        sid = upload(client, h, product, movie.read_bytes())["source_id"]
        sources.append(sid)
        assert clip_worker.process_one()
        url = f"{BASE}/sources/{sid}"
        assert client.patch(url + "/cuts", headers=h, json={"version": 1, "cuts": cuts, "confirm": True}).is_success
        assert client.patch(url + "/one-take", headers=h, json={
            "version": 2, "start_frame": cuts[0], "end_frame": cuts[1], "enabled": True,
        }).is_success
        assert clip_worker.process_one()
    url = f"{BASE}/sources/{sources[0]}/originals"
    assets = client.get(url, headers=h).json()
    assert len(assets) == 2 and all(s["ready"] and s["replace_scope"] == "whole" for s in assets)
    assert client.get(url + "/2/0/45", headers=h).status_code == 404
    assert client.get(url + "/1/15/45", headers=h).status_code == 409
    original = tmp_path / "original.mp4"
    original.write_bytes(client.get(url + "/2/15/45", headers=h).content)
    info = clip_engine._index(original)
    assert info["has_audio"] and info["frame_count"] == 30
    body = dict(version=2, start_frame=15, end_frame=45, candidate_id=sources[1],
                candidate_version=2, candidate_start=15, candidate_end=30)
    assert client.post(url + "/replace", headers=h, json={**body, "candidate_end": 31}).status_code == 404
    response = client.post(url + "/replace", headers=h, json=body)
    assert response.is_success and response.headers["content-type"] == "video/mp4"
    result = tmp_path / "result.mp4"
    result.write_bytes(response.content)
    info = clip_engine._index(result)
    assert info["has_audio"] and info["frame_count"] == 45 and info["duration_ms"] == 1500
    pixels = subprocess.check_output([
        ffmpeg, "-v", "error", "-i", str(result), "-vf", "scale=1:1", "-an", "-pix_fmt", "rgb24",
        "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
    ], timeout=30)
    assert [r > 180 for r in pixels[::3]] == [True]*15 + [False]*15 + [True]*15
    assert [b > 180 for b in pixels[2::3]] == [False]*15 + [True]*15 + [False]*15
    import numpy as np
    audio = np.frombuffer(subprocess.check_output([
        ffmpeg, "-v", "error", "-i", str(result), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1",
    ], timeout=30), dtype="<i2")
    for n, hz in enumerate((400, 1000, 400)):
        assert abs(np.argmax(abs(np.fft.rfft(audio[n*24000:(n+1)*24000]))) * 2 - hz) < 3
    assert client.get(url + "/2/15/45", headers=h).content == original.read_bytes()


def test_cloud_credentials_stay_on_official_api_and_errors_hide_secrets(monkeypatch, tmp_path):
    from app.services import clip_volcengine as volc

    def reply(request):
        assert str(request.url) == volc.ARK_MODELS
        assert request.headers["authorization"] == "Bearer demo-ark-key"
        return volc.httpx.Response(403, json={"message": "rejected demo-ark-key"})

    client = volc.httpx.Client(transport=volc.httpx.MockTransport(reply))
    monkeypatch.setattr(volc.httpx, "Client", lambda **kwargs: client)
    with pytest.raises(volc.CloudError, match="密钥无效") as err:
        volc._call("demo-ark-key", volc.ARK_MODELS)
    assert "demo-ark-key" not in str(err.value)
    for invalid in ("http://upload.volcvod.com", "https://volcvod.com.example.org", "https://example.org"):
        with pytest.raises(volc.CloudError, match="媒体域名") as err:
            volc.transfer(invalid + "/video?sign=demo-private-url", tmp_path / "file")
        assert "demo-private-url" not in str(err.value)


def test_volc_credentials_are_separate_private_and_replace_on_success(
    client, super_admin_headers, operator_headers, db_session, mock_volc,
):
    from app.services import clip_volcengine as volc

    h = super_admin_headers
    ark = BASE + "/volcengine/keys/ark"
    media = BASE + "/volcengine/keys/mediakit"
    for method in ("GET", "PUT", "DELETE"):
        assert client.request(method, ark, headers=operator_headers).status_code == 403
    assert not client.get(ark, headers=h).json()["configured"]
    saved = client.put(ark, headers=h, json={"key": "demo-ark-key"})
    assert saved.json()["seed_visible"] and "demo-ark-key" not in saved.text
    assert not client.get(media, headers=h).json()["configured"]
    record = volc.get_credential_record(db_session, volc.PROVIDERS["ark"])
    assert "demo-ark-key" not in str(record.encrypted_payload) and "key" not in record.meta
    assert client.put(media, headers=h).status_code == 400
    assert len(mock_volc) == 1
    assert client.put(media, headers=h, json={"key": "demo-media-key"}).json()["configured"]
    invalid = client.put(media, headers=h, json={"key": "bad-replacement"})
    assert invalid.status_code == 400 and "bad-replacement" not in invalid.text
    assert client.put(media, headers=h).json()["configured"]
    assert mock_volc[-1][0] == "demo-media-key" and len(mock_volc) == 4
    assert not client.delete(media, headers=h).json()["configured"]
    assert not client.get(media, headers=h).json()["configured"]
    assert client.get(ark, headers=h).json()["configured"]
    assert client.put(media, headers=h, json={"key": "demo-media-key"}).json()["configured"]


def test_cloud_consent_scope_recovery_and_download(client, super_admin_headers, product, fake_engine,
                                                   monkeypatch, db_session, operator_headers, mock_volc):
    from app.services import clip_volcengine as volc

    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    url = f"{BASE}/sources/{sid}"
    assert clip_worker.process_one()
    assert client.get(url, headers=h).json()["clean_enabled"]
    status = url + "/clean"
    body = {"version": 1, "shot": None, "consent": "upload-to-mediakit"}

    def start(**options):
        return client.post(status, headers=h, json={**body, **options})

    assert not clip_worker.process_one()
    assert client.get(status, headers=h).json() == {"version": 1, "configured": False, "jobs": [], "trial": None, "originals": []}
    assert start().status_code == 409
    assert client.put(BASE + "/volcengine/keys/mediakit", headers=h, json={"key": "demo-media-key"}).status_code == 200
    assert client.post(status, headers=h, json={"version": 1}).status_code == 422
    assert start(consent="no").status_code == 422 and start(shot=0).status_code == 422
    assert start(shot=5).status_code == 400
    pending = start().json()
    assert pending["status"] == "queued" and pending["shot"] is None
    assert start().json() == pending
    assert client.get(f"{BASE}/clean/{pending['id']}/preview", headers=h).status_code == 409

    def generate(source, revision, request, progress, checkpoint):
        assert source.id == sid and revision.version == 1
        if request["shot"] is None and "task_id" not in request:
            checkpoint({**request, "task_id": "remote"})
            raise volc.CloudError("连接中断")
        if request["shot"] is None:
            assert request["task_id"] == "remote"
        progress(55)
        root = "Clean/fixture-" + str(request["shot"])
        folder = media_path(root)
        folder.mkdir(parents=True)
        for name in ("clean.mp4", "preview.mp4", "clips.zip"):
            (folder / name).write_bytes(name.encode())
        return {"root": root, "count": 1 if request["shot"] else 4, "shot": request["shot"], "engine": volc.ENGINE}

    monkeypatch.setattr(volc, "process", generate)
    assert clip_worker.process_one()
    failed = client.get(status, headers=h).json()["jobs"][0]
    assert failed["resume"] and failed["error"] == "连接中断" and "token" not in failed
    assert start().json()["id"] == pending["id"]
    assert clip_worker.process_one()
    done = start().json()
    assert done["id"] == pending["id"] and done["status"] == "ready" and done["count"] == 4
    single = start(shot=3).json()
    assert single["id"] != done["id"] and single["shot"] == 3
    assert clip_worker.process_one()
    single_url = f"{BASE}/clean/{single['id']}"
    assert client.get(single_url + "/preview", headers=h).content == b"clean.mp4"
    assert client.get(single_url + "/download?full=true", headers=h).content == b"clean.mp4"
    assert client.get(single_url + "/download", headers=h).status_code == 404
    assert client.get(single_url + "/frames/0", headers=h).status_code == 404
    path = f"{BASE}/clean/{done['id']}"
    assert client.get(path + "/download", headers=h).content == b"clips.zip"
    assert client.get(path + "/download?full=true", headers=h).content == b"clean.mp4"
    result = client.get(path + "/preview", headers=h)
    assert result.content == b"preview.mp4" and "no-store" in result.headers["cache-control"]
    assert client.get(path + "/frames/30", headers=h).status_code == 400
    role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    role.permissions = list(db_session.scalars(select(Permission).where(Permission.module == "clip_lab")))
    db_session.commit()
    for endpoint in (status, path + "/download", path + "/preview", path + "/frames/0"):
        assert client.get(endpoint, headers=operator_headers).status_code == 404
    role.permissions = [p for p in role.permissions if p.code == "clip_lab:read"]
    user = db_session.scalar(select(User).where(User.username == "operator_test"))
    user.brands.append(db_session.get(Brand, product["brand_id"]))
    db_session.commit()
    assert client.get(path + "/preview", headers=operator_headers).status_code == 200
    assert client.get(path + "/download", headers=operator_headers).status_code == 403
    assert client.post(status, headers=operator_headers, json=body).status_code == 403
    assert client.patch(url + "/cuts", headers=h,
                        json={"version": 1, "cuts": [9, 10], "confirm": False}).status_code == 200
    assert not client.get(status, headers=h).json()["jobs"]
    assert start().status_code == 409
    assert start(version=2).json()["id"] != done["id"]
    assert client.get(path + "/download", headers=h).content == b"clips.zip"
    monkeypatch.setattr(settings, "CLIP_CLEAN", False)
    assert client.get(path + "/preview", headers=h).status_code == 404


def test_cloud_analysis_result_never_plays_or_requeues_as_full(
    client, super_admin_headers, product, fake_engine, db_session, mock_volc, monkeypatch,
):
    from app.services import clip_volcengine as volc

    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    revision = db_session.scalar(select(ClipRevision).where(ClipRevision.source_id == sid))
    assert client.put(BASE + "/volcengine/keys/mediakit", headers=h, json={"key": "demo-media-key"}).is_success
    job = ClipJob(source_id=sid, kind="mediakit", revision_id=revision.id, created_by=revision.created_by,
                  status="ready", progress=100, result={"work_key": "FrameIndexes/wrong", "info": {}})
    db_session.add(job)
    db_session.commit()
    url = f"{BASE}/sources/{sid}/clean"
    state = client.get(url, headers=h).json()["jobs"][0]
    assert state["status"] == "failed" and state["blocked"] and "不完整" in state["error"]
    for endpoint in ("preview", "frames/0", "download", "download?full=true"):
        response = client.get(f"{BASE}/clean/{job.id}/{endpoint}", headers=h)
        assert response.status_code == 409 and "不完整" in response.json()["detail"]
    body = {"version": 1, "shot": None, "consent": "upload-to-mediakit"}
    assert client.post(url, headers=h, json=body).status_code == 409
    assert not clip_worker.process_one()

    # Even if an incompatible processor returns analysis data, retain the request scope.
    job.result, job.status = {"token": "internal", "shot": 3}, "queued"
    db_session.commit()
    monkeypatch.setattr(volc, "process", lambda *_: {"work_key": "FrameIndexes/wrong", "info": {}})
    assert clip_worker.process_one()
    state = client.get(url, headers=h).json()["jobs"][0]
    assert state["status"] == "failed" and state["shot"] == 3 and "不完整" in state["error"]


def test_missing_cloud_file_recovers_from_checkpoint_without_new_upload(
    client, super_admin_headers, product, fake_engine, db_session, mock_volc, monkeypatch,
):
    from app.services import clip_volcengine as volc

    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    revision = db_session.scalar(select(ClipRevision).where(ClipRevision.source_id == sid))
    assert client.put(BASE + "/volcengine/keys/mediakit", headers=h, json={"key": "demo-media-key"}).is_success
    checkpoint = dict(engine=volc.ENGINE, root="Clean/missing", token="internal", task_id="original", shot=3, count=1)
    job = ClipJob(source_id=sid, kind="mediakit", revision_id=revision.id, created_by=revision.created_by,
                  status="ready", progress=100, result=checkpoint)
    db_session.add(job)
    db_session.commit()
    url = f"{BASE}/sources/{sid}/clean"
    state = client.get(url, headers=h).json()["jobs"][0]
    assert state["status"] == "failed" and state["resume"] and not state["blocked"]
    assert "task_id" not in state and "token" not in state

    def restore(source, revision, request, progress, save):
        assert request["task_id"] == "original" and request["token"] == "internal"
        folder = media_path(request["root"])
        folder.mkdir(parents=True)
        (folder / "clean.mp4").write_bytes(b"recovered")
        return request

    monkeypatch.setattr(volc, "process", restore)
    body = {"version": 1, "shot": 3, "consent": "upload-to-mediakit"}
    assert client.post(url, headers=h, json=body).json()["id"] == job.id
    assert clip_worker.process_one()
    assert client.get(url, headers=h).json()["jobs"][0]["status"] == "ready"
    for endpoint in ("preview", "download?full=true"):
        assert client.get(f"{BASE}/clean/{job.id}/{endpoint}", headers=h).content == b"recovered"


def test_worker_does_not_claim_unknown_tasks_and_observes_launcher_exit(
    client, super_admin_headers, product, fake_engine, db_session,
):
    import os
    import threading

    sid = upload(client, super_admin_headers, product)["source_id"]
    assert clip_worker.process_one()
    source = db_session.get(ClipSource, sid)
    db_session.add(ClipJob(source_id=sid, kind="future_task", created_by=source.created_by))
    db_session.commit()
    assert clip_worker._claim() is None
    reader, writer = os.pipe()
    stop = threading.Event()
    listener = threading.Thread(target=clip_worker._watch_launcher, args=(reader, stop), daemon=True)
    listener.start()
    assert not stop.is_set()
    os.close(writer)
    listener.join(2)
    os.close(reader)
    assert stop.is_set()


def test_archived_clean_job_hidden(client, super_admin_headers, product, fake_engine, db_session, mock_volc):
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    revision = db_session.scalar(select(ClipRevision).where(ClipRevision.source_id == sid))
    old = ClipJob(source_id=sid, kind="clean", revision_id=revision.id, created_by=revision.created_by,
                  status="ready", result={"engine": "temporal-migan-v2", "root": "Clean/archive"})
    db_session.add(old)
    db_session.commit()
    assert not client.get(f"{BASE}/sources/{sid}/clean", headers=h).json()["jobs"]
    for endpoint in ("preview", "frames/0", "download"):
        assert client.get(f"{BASE}/clean/{old.id}/{endpoint}", headers=h).status_code == 404
    assert db_session.get(ClipJob, old.id).status == "ready"


def test_clean_trial_reuses_only_matching_ready_cloud_shots(
        client, super_admin_headers, product, fake_engine, mock_volc, db_session):
    from app.services.clip_volcengine import ENGINE

    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    source = db_session.get(ClipSource, sid)
    revision = db_session.scalar(select(ClipRevision).filter_by(source_id=sid, version=1))
    url = f"{BASE}/sources/{sid}"
    data = {"root": "Clean/trial-reference", "engine": ENGINE, "count": 1, "shot": 4,
            "timing": {"total_s": 338.468}, "token": "private"}
    cloud = ClipJob(source_id=sid, kind="mediakit", revision_id=revision.id, status="ready",
                    created_by=source.created_by, result=data)
    db_session.add(cloud)
    db_session.commit()
    folder = media_path(data["root"])
    folder.mkdir(parents=True)
    movie = folder / "clean.mp4"

    def trial(version, start):
        assert client.patch(url + "/cuts", headers=h, json={
            "version": version-1, "cuts": [10, 12, start], "confirm": True,
        }).is_success
        dest = media_path(f"CleanTrials/{sid}/v{version}")
        dest.mkdir(parents=True)
        (dest / "shot.mp4").write_bytes(b"trial")
        (dest / "report.json").write_text(json.dumps(dict(
            engine="propainter", source_id=sid, source_sha256=source.content_sha256, version=version,
            shot=4, start_frame=start, end_frame=30, fps=30, height=80, input_width=80, input_height=64,
            device="RTX 4060", peak_mib=2733, times={"total": 193, "inference": 169},
            reference={"id": 999})))

    trial(2, 22)
    assert client.get(url + "/clean", headers=h).json()["trial"]["reference"] is None
    movie.write_bytes(b"cloud")
    body = client.get(url + "/clean", headers=h).json()
    assert body["jobs"] == [] and body["trial"]["device"] == "RTX 4060"
    ref = body["trial"]["reference"]
    assert ref["id"] == cloud.id and ref["timing"]["total_s"] == 338.468
    assert "token" not in ref and "root" not in ref
    trial(3, 23)
    assert client.get(url + "/clean", headers=h).json()["trial"]["reference"] is None


def test_clean_trial_bound_to_source_and_revision(client, super_admin_headers, product, fake_engine,
                                                  monkeypatch, db_session):
    monkeypatch.setattr(settings, "CLIP_CLEAN", True)
    h = super_admin_headers
    sid = upload(client, h, product)["source_id"]
    assert clip_worker.process_one()
    source = db_session.get(ClipSource, sid)
    folder = media_path(f"CleanTrials/{sid}/v1")
    folder.mkdir(parents=True)
    status = f"{BASE}/sources/{sid}/clean"
    trial = status + "/trial/1"
    report = dict(engine="propainter", source_id=sid, version=1, shot=4, source_sha256=source.content_sha256,
                  baseline="migan-ocr-v1", start_frame=22, end_frame=30, fps=30, height=80,
                  input_width=80, input_height=64, times={"total": 29, "inference": 20},
                  prior_dirs=["private", "internal"])
    metadata = folder / "report.json"
    metadata.write_text(json.dumps(report))
    (folder / "comparison.mp4").write_bytes(b"three")
    assert client.get(status, headers=h).json()["trial"] is None
    assert client.get(trial + "/shot", headers=h).status_code == 404
    (folder / "shot.mp4").write_bytes(b"one")
    body = client.get(status, headers=h).json()
    assert body["trial"]["shot"] == 4 and body["trial"]["times"]["inference"] == 20
    assert "prior_dirs" not in body["trial"] and "source_sha256" not in body["trial"]
    assert not body["jobs"] and "baseline" not in body["trial"]
    assert client.get(trial + "/shot", headers=h).content == b"one"
    assert client.get(trial + "/comparison", headers=h).status_code == 404
    assert client.get(trial + "/report", headers=h).status_code == 404
    assert client.get(status + "/trial/2/shot", headers=h).status_code == 404
    assert client.get(trial + "/shot").status_code in (401, 403)
    for change in ({"start_frame": 23}, {"shot": 1}, {"source_sha256": "other"}, {"version": 2}):
        metadata.write_text(json.dumps({**report, **change}))
        assert client.get(status, headers=h).json()["trial"] is None
        assert client.get(trial + "/shot", headers=h).status_code == 404
    metadata.write_text("incomplete")
    assert client.get(status, headers=h).json()["trial"] is None
    metadata.write_text(json.dumps(report))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.get(trial + "/shot", headers=h).status_code == 404
    assert client.get(status, headers=h).json()["trial"] is None
