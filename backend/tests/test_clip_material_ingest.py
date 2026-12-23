"""Direct-to-library upload, independent cut revisions and automatic publishing."""
import pytest
from sqlalchemy import select

from app import clip_worker
from app.config import settings
from app.models import (Brand, ClipAsset, ClipGroupLabel, ClipJob, ClipLibraryImport, ClipRevision,
                        ClipSource, Permission, Role, User)
from app.services import clip_actions, clip_captions, clip_library_jobs as jobs, clip_originals, clip_remix
from test_clip_engine import _source, ffmpeg
from test_clip_lab import BASE, fake_engine, product, upload
from test_clip_library import demo


def test_material_upload_and_recut(client, super_admin_headers, product, db_session,
                                   monkeypatch, tmp_path, ffmpeg):
    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", False)
    scans = []
    monkeypatch.setattr(clip_captions, "residual", lambda _, path, a, b, library: scans.append((a, b)) or [])
    data = _source(ffmpeg, tmp_path, [0]*36 + [1]*48 + [2]*96).read_bytes()
    material = {**product, "destination": "material"}
    benchmark = upload(client, h, product, data)["source_id"]
    sid = upload(client, h, material, data, "batch-one")["source_id"]
    assert sid != benchmark
    assert upload(client, h, material, data, "batch-two") == {"duplicate": True, "source_id": sid}

    def records(batch="batch-one"):
        return client.get(BASE+"/assets/imports", headers=h, params={"batch_id": batch}).json()

    def shots():
        db_session.expire_all()
        return {row.start_frame: row.id for row in db_session.scalars(
            select(ClipAsset).filter_by(source_id=sid, active=True, kind="shot"))}

    assert [s["id"] for s in client.get(BASE+"/sources", headers=h).json()["items"]] == [benchmark]
    assert records("missing") == []
    assert records()[0]["stage"] == "analysis" and not records()[0]["can_review"]
    assert clip_worker.process_one() and clip_worker.process_one()
    assert records("batch-two")[0]["can_review"]
    assert records()[0]["status"] == "queued"
    jobs.discover()
    assert jobs.process_one()
    assert records()[0]["status"] == "ready", records()
    automatic = shots()
    assert set(automatic) == {0, 36, 84}
    assert len(scans) == 3
    assert not db_session.scalar(select(ClipLibraryImport).filter_by(source_id=benchmark))
    assert not clip_remix.Inputs(db_session, db_session.get(ClipSource, benchmark)).assets
    with pytest.raises(ValueError):
        clip_remix.Inputs(db_session, db_session.get(ClipSource, sid))

    def cuts(source, version, frames):
        return client.patch(f"{BASE}/sources/{source}/cuts", headers=h,
                            json={"version": version, "cuts": frames, "confirm": False})

    assert cuts(benchmark, 1, [25, 84]).status_code == 403
    assert cuts(sid, 1, [25, 84]).status_code == 200
    assert cuts(sid, 1, [20, 84]).status_code == 409
    stale = jobs._claim()
    assert cuts(sid, 2, [23, 84]).status_code == 200
    assert len(records()) == 1
    assert shots() == automatic
    assert db_session.get(ClipLibraryImport, stale[0]).status == "superseded"
    assert jobs.process_one()
    current = shots()
    assert set(current) == {0, 23, 84} and current[84] == automatic[84]
    assert len(scans) == 5
    assert client.get(f"{BASE}/sources/{benchmark}", headers=h).json()["cuts"] == [36, 84]
    jobs.discover()
    assert not jobs.process_one()
    assert not db_session.scalar(select(ClipJob).filter_by(kind="mediakit"))


def test_failed_cut_visible_and_retryable(client, super_admin_headers, product):
    h = super_admin_headers
    sid = upload(client, h, {**product, "destination": "material"}, b"invalid")["source_id"]
    assert clip_worker.process_one()
    row, = client.get(BASE+"/assets/imports", headers=h).json()
    assert row["source_id"] == sid and row["status"] == "failed" and row["errors"]
    assert not row["can_review"]
    assert client.post(f"{BASE}/sources/{sid}/retry", headers=h).status_code == 200
    assert client.get(BASE+"/assets/imports", headers=h).json()[0]["status"] == "queued"


def test_direct_upload_keeps_whole_groups_and_publishes_clean_children(
        client, super_admin_headers, product, db_session, monkeypatch, tmp_path, ffmpeg):
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", False)
    data = _source(ffmpeg, tmp_path, [0]*36 + [1]*48 + [2]*96).read_bytes()
    sid = upload(client, super_admin_headers, {**product, "destination": "material"}, data)["source_id"]
    assert clip_worker.process_one()
    source = db_session.get(ClipSource, sid)
    rev = db_session.scalar(select(ClipRevision).filter_by(source_id=sid))
    db_session.add(ClipJob(kind="recommend", source_id=sid, revision_id=rev.id, status="ready",
                           result={"groups": [{"start_frame": 0, "end_frame": 84}]}, created_by=source.created_by))
    db_session.add(ClipGroupLabel(source_id=sid, revision_id=rev.id, category="one_take",
                                 start_frame=84, end_frame=180, created_by=source.created_by))
    clip_originals.enqueue(db_session, source, rev)
    db_session.commit()
    assert clip_worker.process_one()
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [demo(1, [0, 36, 84, 180])])
    monkeypatch.setattr(clip_captions, "residual", lambda *args: [])
    assert jobs.process_one()
    whole = {a.kind: a for a in db_session.scalars(select(ClipAsset).filter_by(source_id=sid, active=True))}
    assert set(whole) == {"kol", "one_take", "shot", "demo"}
    assert whole["kol"].original and whole["one_take"].original
    assert not whole["demo"].original and not whole["shot"].original
    cleaned = db_session.scalars(select(ClipJob).filter_by(source_id=sid, kind="library_clean"))
    assert [(j.result["shot"], j.result["edition"]) for j in cleaned] == [(1, "silent"), (2, "silent")]


def test_importers_can_proofread_own_material_without_developer_mode(
        client, super_admin_headers, operator_headers, product, db_session, monkeypatch, fake_engine):
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", False)
    role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    role.permissions = list(db_session.scalars(select(Permission).where(
        Permission.code.in_(["clip_lab:read", "clip_lab:import"]))))
    db_session.commit()
    material = {**product, "destination": "material"}
    other = upload(client, super_admin_headers, material)["source_id"]
    assert client.get(BASE+"/assets/imports", headers=operator_headers).json() == []
    user = db_session.scalar(select(User).filter_by(username="operator_test"))
    user.brands.append(db_session.get(Brand, product["brand_id"]))
    db_session.commit()
    own = upload(client, operator_headers, material, b"second")["source_id"]
    assert clip_worker.process_one() and clip_worker.process_one()
    rows = client.get(BASE+"/assets/imports", headers=operator_headers).json()
    assert {r["source_id"]: r["can_review"] for r in rows} == {own: True, other: False}
    payload = {"version": 1, "cuts": [9, 22], "confirm": True}
    assert client.patch(f"{BASE}/sources/{other}/cuts", headers=operator_headers, json=payload).status_code == 403
    detail = client.patch(f"{BASE}/sources/{own}/cuts", headers=operator_headers, json=payload).json()
    assert detail["confirmed"] and detail["can_review"] and not detail["clean_enabled"]
