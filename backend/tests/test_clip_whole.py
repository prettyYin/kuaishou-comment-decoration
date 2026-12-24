"""Natural-length originals and retimed local material in the same batch."""
from types import SimpleNamespace as NS

import numpy as np
from sqlalchemy import select

from app import clip_worker
from app.models import ClipGroupLabel, ClipJob, ClipRevision
from app.services import clip_library_jobs as jobs, clip_originals, clip_whole
from app.services.clip_combinations import Pick, Space, picture, recipe
from test_clip_engine import _decoded_colors, _ff
from test_clip_remix import API, ffmpeg, pair, scene
from test_clip_studio import payload


def test_retimed_recommendation_needs_matching_picture_and_relative_cuts():
    a = dict(lengths=[120, 45, 60, 75], signature="bb001122", duration_ms=10000)
    faster = dict(lengths=[96, 36, 48, 60], signature="bb001123", duration_ms=8000)
    assert clip_whole.same_recording(a, faster)
    assert not clip_whole.same_recording(a, dict(faster, signature="ffffffff"))
    assert not clip_whole.same_recording(a, dict(faster, lengths=[36, 96, 48, 60]))
    assert not clip_whole.same_recording(a, {})


def test_whole_branch_skips_children_checks_presenters_and_subtracts_history():
    def option(a, b, asset=None, speaker=None, whole=False):
        row = NS(start_frame=a, end_frame=b, replacement=NS(asset_id=asset, segment=None) if asset else None)
        return Pick(row, str(asset), frozenset([f"person/{speaker}"] if speaker else []),
                    0 if asset else b-a, whole=whole)

    groups = [[option(0, 10)], [option(10, 30, 1, "a", True), option(10, 20, speaker="b")],
              [option(20, 30, 2), option(20, 30)], [option(30, 40, 3, "b", True), option(30, 40, speaker="c")]]
    s = Space(groups, [])
    assert s.capacity == {10: 1, 20: 1, 30: 1}
    picks = next(s.generate(10))
    assert recipe(picks) == {"10": [1, None], "30": [3, None]}
    assert picture(s.resolve(recipe(picks))) == picture(picks)
    assert not s.resolve({**recipe(picks), "20": [2, None]})
    assert not s.resolve({"20": [2, None], "30": [3, None]})
    assert Space(groups, [picture(picks)]).capacity == {20: 1, 30: 1}
    pinned = option(0, 10, 4, "c")
    pinned.pinned = True
    assert Space([[pinned], *groups[1:]], []).capacity == {0: 1}


def test_natural_silent_take_and_clean_local_in_one_movie(
        pair, client, super_admin_headers, db_session, ffmpeg, tmp_path):
    source, donor, _ = pair
    db = db_session
    for s, a, b in ((source, 60, 120), (donor, 20, 48)):
        s.stream_info = dict(s.stream_info, width=64, height=96)
        rev = db.scalar(select(ClipRevision).filter_by(source_id=s.id, version=s.version))
        db.add(ClipGroupLabel(source_id=s.id, revision_id=rev.id, created_by=s.created_by,
                              category="one_take", start_frame=a, end_frame=b))
        clip_originals.enqueue(db, s, rev)
    db.commit()
    assert clip_worker.process_one() and clip_worker.process_one()
    jobs.discover()
    while jobs.process_one():
        pass
    db.expire_all()
    url = f"{API}/studio/{source.id}"

    def post(path, **body):
        r = client.post(url + path, headers=super_admin_headers, json=body)
        assert r.is_success, r.text
        return r.json()

    result = post("/plan")
    assert [n.get("section") for n in result["tree"]] == [None, "one_take", None]
    first, middle, last = result["plan"]["positions"]
    assert not first["replacement"]
    assert middle["replacement"]["whole"] == "one_take" and middle["replacement"]["speed"] == 1
    assert not last["replacement"]["whole"] and last["replacement"]["speed"] == 1.2
    assert result["repeat"] * 3 == result["total"]
    key, = post("/batches", **payload(result))["ids"]
    assert clip_worker.process_one()
    response = client.post(f"{API}/remixes/{key}/exports", headers=super_admin_headers)
    assert response.is_success, response.text[:250]
    path = tmp_path / "mixed.mp4"
    path.write_bytes(response.content)
    assert _decoded_colors(ffmpeg, path) == [0]*60 + [2]*28 + [1]*72
    samples = np.frombuffer(_ff(ffmpeg, "-i", path, "-ac", 1, "-ar", 30000, "-f", "s16le", "-"), "<i2")
    assert np.std(samples[10000:50000]) > 100
    assert np.std(samples[65000:82000]) < 10
    assert np.std(samples[95000:145000]) > 100
    post("/locks", key="60-120", version=result["version"], job=key)
    pinned = post("/plan", parent=key)
    assert pinned["tree"][1]["section"] == "one_take"
    assert pinned["plan"]["positions"][1]["replacement"] == middle["replacement"]


def test_kol_original_replaces_all_children_but_respects_child_lock(
        pair, client, super_admin_headers, db_session):
    donor, source, _ = pair
    db = db_session
    # The original benchmark is silent. Its replacement has speech and a
    # different length, so audio presence must come from the selected plan.
    for s, a, b in ((source, 48, 180), (donor, 0, 120)):
        s.stream_info = dict(s.stream_info, width=64, height=96)
        rev = db.scalar(select(ClipRevision).filter_by(source_id=s.id, version=s.version))
        db.add(ClipJob(source_id=s.id, revision_id=rev.id, created_by=s.created_by, kind="recommend",
                       status="ready", result={"groups": [{"start_frame": a, "end_frame": b}]}))
        clip_originals.enqueue(db, s, rev)
    db.commit()
    assert clip_worker.process_one() and clip_worker.process_one()
    jobs.discover()
    while jobs.process_one():
        pass
    url = f"{API}/studio/{source.id}"

    def plan():
        r = client.post(url+"/plan", headers=super_admin_headers, json={})
        assert r.is_success, r.text
        return r.json()

    data = plan()
    assert data["tree"][-1]["section"] == "kol"
    assert all("section" not in child for child in data["tree"][-1]["children"])
    last = data["plan"]["positions"][-1]
    assert last["start_frame"] == 48 and last["end_frame"] == 180
    assert last["replacement"]["whole"] == "kol" and last["replacement"]["original"]
    assert data["plan"]["has_audio"] and not data["plan"]["trial"]
    pin = client.post(url+"/locks", headers=super_admin_headers,
                      json={"key": "120-180", "version": data["version"]})
    assert pin.is_success, pin.text
    locked = plan()
    assert locked["tree"][-1]["section"] == "kol"
    assert locked["plan"]["positions"][-1]["start_frame"] == 120
    assert not locked["plan"]["positions"][-1]["replacement"]
    assert not any((p["replacement"] or {}).get("whole") for p in locked["plan"]["positions"])
    assert not locked["plan"]["has_audio"]
