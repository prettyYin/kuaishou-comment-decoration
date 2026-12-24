"""Exercise matching, the actual leased worker and authenticated video delivery offline."""
import json
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import func, select

from app import clip_worker
from app.config import settings
from app.models import ClipAsset, ClipJob, ClipOutputUsage, ClipRevision, ClipSource
from app.services import clip_catalog, clip_engine as engine, clip_library_media as media
from app.services import clip_remix as remix, clip_remix_media as renderer
from test_clip_engine import _decoded_colors, _ff, _source, ffmpeg
from test_clip_library import ready, run, scene

API = "/api/v1/clip-lab"


def _profile(first, last, end, use, **extra):
    label = clip_catalog.CatalogLabel(source_id=1, version=1, first_shot=first, last_shot=last,
                                      kind="demo" if first != last else "shot", name=use,
                                      category="使用演示", uses=[use], **extra)
    return first, last, label.kind, end, label.model_dump()


@pytest.fixture()
def pair(scene, db_session, tmp_path, monkeypatch, ffmpeg):
    # The solid-colour fixtures contain no text. Test the caption detector separately.
    from app.services import clip_captions
    monkeypatch.setattr(clip_captions, "residual", lambda *args: [])
    db = db_session
    source, rev = scene
    rev.cuts = [60, 120]
    donor = ClipSource(brand_id=source.brand_id, spu_id=source.spu_id, created_by=source.created_by,
                       original_name="候选.mp4", storage_key="donor.mp4", size_bytes=123,
                       content_sha256="b"*64, work_key="other", version=1)
    db.add(donor)
    db.flush()
    other = ClipRevision(source_id=donor.id, created_by=source.created_by, version=1,
                         kind="original", cuts=[20, 48, 120])
    db.add(other)
    for s, colors in [(source, [0]*180), (donor, [1]*20+[2]*28+[1]*72+[2]*60)]:
        path = _source(ffmpeg, tmp_path, colors, audio=s is source).rename(tmp_path / s.storage_key)
        info = engine._index(path)
        s.stream_info = {k: info[k] for k in ("frame_count", "has_audio", "duration_ms")}
        work = tmp_path / s.work_key
        work.mkdir()
        (work / "index.json").write_text(json.dumps(info))
        db.add(ClipJob(source_id=s.id, created_by=s.created_by, kind="analyze", status="ready"))
    db.add(ClipJob(source_id=source.id, created_by=source.created_by, kind="script", status="ready",
                   result={"lines": [dict(start_ms=0, end_ms=1000, origin="screen", text="屏幕字"),
                                     dict(start_ms=50, end_ms=2000, text="旧", edit="测试口播")]}))
    db.commit()
    def labels(s, *_):
        if s.id == source.id:
            return [_profile(1, 1, 60, "抹开"), _profile(2, 2, 120, "保留", speech=True),
                    _profile(3, 3, 180, "展示")]
        return [_profile(3, 3, 120, "展示"), _profile(1, 2, 48, "抹开")]
    monkeypatch.setattr(clip_catalog, "_labels", labels)
    root = ready(db, tmp_path, donor, other, info, None)
    assert run(db).status == "ready"
    return source, donor, root


def unlock(client, headers, source):
    path = f"{API}/studio/{source.id}/locks"
    assert client.post(path, headers=headers, json=dict(key="0-60", version=0, remove=True)).is_success


def test_two_replacements_cross_file_endpoints_audio_and_reexport(
        pair, db_session, client, super_admin_headers, operator_headers, ffmpeg, tmp_path):
    s, donor, root = pair
    db, h = db_session, super_admin_headers
    url = f"{API}/sources/{s.id}/remix"
    assert client.get(url, headers=operator_headers).status_code in (403, 404)
    assert client.get(url, headers=h).json()["positions"][0]["replacement"] is None
    unlock(client, h, s)
    response = client.get(url, headers=h)
    assert response.is_success, response.text
    plan = response.json()
    assert plan["replaced"] == 2 and plan["status"] == "partial"
    first, middle, last = plan["positions"]
    assert first["speech"] == "测试口播" and "口型" in middle["reason"]
    assert first["replacement"]["speed"] == .8 and last["replacement"]["speed"] == 1.2
    assert first["replacement"]["last_shot"] == 2
    payload = dict(token=plan["token"], starts=[0, 120])
    for extra, code in [(dict(token="f"*64), 409), (dict(starts=[0, 0]), 400),
                        (dict(starts=[60]), 400), (dict(path="fake.mp4"), 422)]:
        assert client.post(url, headers=h, json={**payload, **extra}).status_code == code
    job = client.post(url, headers=h, json=payload).json()
    link = f"{API}/remixes/{job['id']}"
    assert client.get(url+"es", headers=h).json() == [job["id"]]
    assert client.post(link+"/exports", headers=h).status_code == 409
    assert clip_worker.process_one()
    result = client.get(link, headers=h).json()
    assert result["status"] == "ready", result
    assert "storage_key" not in str(result) and "Clean/" not in str(result)
    assert client.get(link+"/preview", headers=h).content[4:8] == b"ftyp"
    assert db.scalar(select(func.count()).select_from(ClipOutputUsage)) == 0
    assert client.post(link+"/exports", headers=operator_headers).status_code in (403, 404)
    out = tmp_path / "new.mp4"
    out.write_bytes(client.post(link+"/exports", headers=h).content)
    assert _decoded_colors(ffmpeg, out) == [1]*20+[2]*28+[0]*60+[1]*72
    def packets(path):
        return _ff(ffmpeg, "-i", path, "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "pipe:1")
    assert packets(out) == packets(tmp_path / s.storage_key)
    assert client.post(link+"/exports", headers=h).content == out.read_bytes()
    assert db.scalar(select(func.count()).select_from(ClipOutputUsage)) == 2
    asset_id = first["replacement"]["asset_id"]
    assert client.get(f"{API}/assets/{asset_id}", headers=h).json()["item"]["usage_count"] == 1
    (root / "clips/clip_00000001.mp4").unlink()
    assert client.post(link+"/exports", headers=h).status_code == 409
    assert client.get(link+"/preview", headers=h).status_code == 409
    updated = client.get(url, headers=h).json()
    assert updated["replaced"] == 1 and updated["positions"][0]["reason"] == remix.UNAVAILABLE
    assert client.post(url, headers=h, json=payload).status_code == 409
    donor.version += 1
    db.commit()
    assert client.get(url, headers=h).json()["status"] == "unchanged"


def test_selection_and_failed_render_cannot_count(pair, db_session, client, super_admin_headers, tmp_path):
    s, donor, root = pair
    h = super_admin_headers
    unlock(client, h, s)
    url = f"{API}/sources/{s.id}/remix"
    plan = client.get(url, headers=h).json()
    job = client.post(url, headers=h, json=dict(token=plan["token"], starts=[0])).json()
    assert job["plan"]["replaced"] == 1
    assert job["plan"]["positions"][-1]["replacement"] is None
    s.version += 1
    db_session.commit()
    assert clip_worker.process_one()
    url = f"{API}/remixes/{job['id']}"
    assert client.get(url, headers=h).json()["status"] == "failed"
    assert client.post(url+"/exports", headers=h).status_code == 409
    assert not db_session.scalar(select(ClipOutputUsage))


def test_vfr_silent_target_retains_pts_and_rejects_donor_audio(ffmpeg, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    src = tmp_path / "vfr.mp4"
    _ff(ffmpeg, "-f", "lavfi", "-i", "color=black:size=64x96:r=30:d=1",
        "-vf", "setpts='if(lt(N,10),N,if(lt(N,20),2*N-10,N+10))'",
        "-fps_mode", "passthrough", "-bf", "0", "-c:v", "libx264", src)
    info = engine._index(src)
    (tmp_path / "work").mkdir()
    (tmp_path / "work/index.json").write_text(json.dumps(info))
    donor = _source(ffmpeg, tmp_path, [1]*180, audio=True)
    plan = NS(positions=[NS(start_frame=0, end_frame=10, replacement=None),
                         NS(start_frame=10, end_frame=20, replacement=NS(duration_ms=600)),
                         NS(start_frame=20, end_frame=30, replacement=None)])
    clips = [dict(at=10, files=[dict(key=donor.name, stamp=media.stamp(donor), base=0,
                                   start=60, end=78, offset_ms=0)])]
    out = tmp_path / "master.mp4"
    renderer.render(NS(storage_key=src.name, work_key="work"), plan, clips, out,
                    tmp_path / "preview.mp4", lambda _: None)
    actual = engine._index(out)
    assert not actual["has_audio"] and actual["frame_count"] == 38
    assert actual["duration_ms"] == info["duration_ms"]
    assert actual["frame_times_ms"][28] == pytest.approx(info["frame_times_ms"][20], abs=.01)
    assert _decoded_colors(ffmpeg, out)[10:28] == [1]*18


def test_trial_only_with_permission_and_no_credit_for_download(
        pair, db_session, client, super_admin_headers, monkeypatch):
    source, _, _ = pair
    url = f"{API}/sources/{source.id}/remix"
    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.get(url + "?trial=true", headers=h).status_code == 403
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    unlock(client, h, source)
    plan = client.get(url + "?trial=true", headers=h).json()
    job = client.post(url, headers=h, json=dict(token=plan["token"], trial=True, starts=[0])).json()
    assert client.get(url+"es?details=true", headers=h).json() == []
    assert clip_worker.process_one()
    link = f"{API}/remixes/{job['id']}"
    db_session.get(ClipAsset, plan["positions"][0]["replacement"]["asset_id"]).active = False
    db_session.commit()
    recent, = client.get(url+"es?details=true", headers=h).json()
    assert recent["id"] == job["id"] and recent["created"] and not recent["filename"]
    assert recent["description"] == "第 1 镜试片"
    studio = f"{API}/studio/{source.id}"
    response = client.post(studio+"/plan", params={"result": job["id"]}, json={}, headers=h)
    assert response.is_success, response.text
    assert response.json()["tree"][0]["children"] == []
    assert response.json()["tree"][0]["speech"] == plan["positions"][0]["speech"]
    # Retired material can still be watched, never silently pinned to a new plan.
    pin = dict(key="0-60", job=job["id"], version=response.json()["version"])
    assert client.post(studio+"/locks", json=pin, headers=h).status_code == 409
    assert client.get(link+"/preview", headers=h).content[4:8] == b"ftyp"
    assert client.post(link+"/exports", headers=h).content[4:8] == b"ftyp"
    assert not db_session.scalar(select(ClipOutputUsage))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    assert client.get(link, headers=h).status_code == 404
    assert client.get(link+"/preview", headers=h).status_code == 404
    assert client.post(link+"/exports", headers=h).status_code == 404
    assert client.get(url+"es", headers=h).json() == []
    assert client.get(url+"es?details=true", headers=h).json() == []


def test_closest_approved_segment_wins_and_keeps_exact_slice(
        pair, db_session, client, super_admin_headers, ffmpeg, tmp_path):
    source, donor, _ = pair
    db, h = db_session, super_admin_headers
    shot = db.scalar(select(ClipAsset).filter_by(source_id=donor.id, first_shot=3))
    span = dict(name="独立抹开", start=53, end=113, uses=["抹开"], features=[], duration_ms=2000)
    shot.profile = dict(shot.profile, uses=[], spans=[span])
    db.commit()
    unlock(client, h, source)
    url = f"{API}/sources/{source.id}/remix"
    plan = client.get(url, headers=h).json()
    item = plan["positions"][0]["replacement"]
    assert (item["asset_id"], item["segment"], item["speed"]) == (shot.id, 0, 1)
    assert plan["replaced"] == 1
    job = client.post(url, headers=h, json=dict(token=plan["token"], starts=[0])).json()
    assert clip_worker.process_one()
    task = db.get(ClipJob, job["id"])
    piece, = task.result["inputs"]["clips"][0]["files"]
    assert (piece["start"], piece["end"], piece["base"]) == (53, 113, 48)
    assert _decoded_colors(ffmpeg, tmp_path / task.result["folder"] / "movie.mp4") == [1]*60 + [0]*120
    shot.profile = dict(shot.profile, spans=[])
    db.commit()
    assert client.post(f"{API}/remixes/{job['id']}/exports", headers=h).status_code == 409
    assert not db.scalar(select(ClipOutputUsage))


def test_outside_speed_limits_and_retained_duplicate_cannot_win(pair, db_session, monkeypatch):
    s, donor, _ = pair
    db = db_session
    # Both endpoints now sit just outside 0.8 / 1.2. No trimming, padding or looping.
    rev = db.scalar(select(ClipRevision).filter_by(source_id=s.id))
    rev.cuts = [61, 121]
    monkeypatch.setattr(clip_catalog, "_labels", lambda *_: [
        _profile(1, 1, 61, "抹开"), _profile(3, 3, 180, "展示")])
    plan = remix.build(remix.Inputs(db, s), False, keep_opening=False)
    assert plan.status == "unchanged"
    assert plan.positions[0].reason == plan.positions[-1].reason == remix.DURATION
    rev.cuts = [60, 120]
    # The middle shot has no library asset. Its confirmed repeat must still block the donor.
    token = dict(token="known", offset=0)
    monkeypatch.setattr(clip_catalog, "_labels", lambda *_: [
        _profile(1, 1, 60, "抹开"), _profile(2, 2, 120, "保留", copies=[dict(token, start=60, end=119)])])
    demo = db.scalar(select(ClipAsset).filter_by(source_id=donor.id, kind="demo"))
    demo.profile = dict(demo.profile, copies=[dict(token, start=0, end=48)])
    assert remix.build(remix.Inputs(db, s), False, keep_opening=False).status == "unchanged"
