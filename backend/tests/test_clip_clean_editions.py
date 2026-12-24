"""Offline tests. No service credentials, personal media or network requests."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import ClipAsset, ClipJob, ClipNameAllocation, ClipRevision
from app.services import clip_actions, clip_engine as engine, clip_library as lib
from app.services import clip_library_jobs as jobs, clip_library_media as media, clip_originals
from app.services import clip_remix, clip_candidates
from scripts.clip_library_clean import Shot
from test_clip_engine import ffmpeg
from test_clip_library import URL, demo, run, sample, scene


def test_kol_original_and_clean_members_coexist(scene, db_session, tmp_path, ffmpeg, monkeypatch,
                                              client, super_admin_headers):
    source, rev = scene
    db = db_session
    info = sample(ffmpeg, tmp_path, source, rev)
    bounds = [0, *rev.cuts, 474]
    monkeypatch.setattr(clip_actions, "material_units", lambda *_: [demo(3, bounds)])
    db.add(ClipJob(source_id=source.id, created_by=source.created_by, kind="recommend",
                   status="ready", revision_id=rev.id, result={"groups": [{"start_frame": 267, "end_frame": 474}]}))
    db.commit()
    parent, = clip_originals.ranges(db, source, rev)
    original = clip_originals.asset_path(source, parent)
    original.parent.mkdir(parents=True)
    engine._encode(tmp_path/source.storage_key, info, 267, 474, original)
    original_bytes = original.read_bytes()
    assert run(db).status == "ready"

    def assets():
        return {(a.kind, a.first_shot): a for a in db.scalars(select(ClipAsset).where(ClipAsset.active))}

    initial = {k: a.id for k, a in assets().items()}
    assert len(initial) == 4
    numbers = set(db.execute(select(ClipNameAllocation.asset_id, ClipNameAllocation.serial)))
    for n in (3, 4):
        start, end = bounds[n-1:n+1]
        root = f"Clean/{source.id}/v{rev.version}/shot{n}"
        path = tmp_path/root/"clean.mp4"
        path.parent.mkdir(parents=True)
        engine._encode(tmp_path/source.storage_key, dict(info, has_audio=False), start, end, path)
        db.add(ClipJob(source_id=source.id, revision_id=rev.id, created_by=source.created_by,
                       kind=media.SHOT_JOB, status="ready", result=dict(
                           schema=1, shot=n, start=start, end=end, source_hash=source.content_sha256,
                           checked=True, root=root, stamp=media.stamp(path), edition="silent")))
        db.commit()
        assert run(db).status == "ready"
        rows = assets()
        assert {k: a.id for k, a in rows.items()} == initial
        assert not rows["shot", n].original
        assert rows["demo", 3].original == (n == 3)
        assert rows["kol", 3].original
        listed = client.get(URL, headers=super_admin_headers).json()["items"]
        assert {r["id"] for r in listed} == {initial["kol", 3], initial["shot" if n == 3 else "demo", 3]}
    assert set(db.execute(select(ClipNameAllocation.asset_id, ClipNameAllocation.serial))) == numbers
    assert original_bytes == original.read_bytes()
    assert engine._index(media.render(db, rows["kol", 3], source, "export"))["has_audio"]
    for mode in ("preview", "export"):
        out = media.render(db, rows["demo", 3], source, mode)
        assert not engine._index(out)["has_audio"]
        assert engine._index(out)["frame_count"] == 207
    context = clip_remix.Inputs(db, source)
    assert len(context.resolve(clip_candidates.View(context.assets[initial["demo", 3]]))) == 2
    jobs.discover()
    assert not jobs.process_one()
    path.unlink()
    assert run(db).status == "partial"
    assert assets()["demo", 3].original
    assert not assets()["shot", 3].original

    # Confirming unchanged cuts must link the good file to the current
    # revision, without trusting a missing file or starting another model.
    source.version += 1
    confirmed = ClipRevision(source_id=source.id, created_by=source.created_by, version=source.version,
                             kind="confirmed", cuts=rev.cuts)
    db.add(confirmed)
    db.commit()
    jobs.discover()
    while jobs.process_one():
        pass
    db.expire_all()
    rows = assets()
    assert not rows["shot", 3].original and rows["shot", 4].original
    assert rows["kol", 3].original and original_bytes == original.read_bytes()
    edition, = db.scalars(select(ClipJob).filter_by(revision_id=confirmed.id, kind=media.SHOT_JOB))
    assert edition.result["shot"] == 3 and edition.result["edition"] == "silent"
    jobs.discover()
    assert not jobs.process_one()


def test_unclassified_speech_and_partial_groups_are_not_silent_candidates():
    parent = media.Piece("original", 0, 40, "", None)
    files = [media.Piece(str(n), n, n+10, "", n, "silent") for n in range(0, 40, 10)]
    def item(name, start, end, *, kind="shot", speech=False):
        return lib.Entry(kind, 1, 1, start, end, {"name": name, "profile": {"speech": speech}},
                         True, [(parent, start, end)])
    speech = item("讲解", 10, 20, speech=True)
    unknown = item("未分类", 20, 30)
    mixed = item("组合", 0, 20, kind="demo")
    sub = item("动作", 3, 9, kind="part")
    lib._apply_editions([speech, unknown, mixed, sub], files)
    assert speech.original and unknown.original and mixed.original
    assert not sub.original and sub.slices == [(files[0], 3, 9)]
    kept = media.Piece("keep", 20, 30, "", 55, "keep_audio")
    lib._apply_editions([unknown], [kept])
    assert unknown.slices == [(kept, 20, 30)]


def test_no_external_processing_for_titles_unknown_or_without_explicit_selection(tmp_path, monkeypatch):
    from scripts import clip_library_clean as batch
    source = SimpleNamespace(id=3, content_sha256="x")
    def shot(n, top, edition="silent"):
        return Shot(source, SimpleNamespace(version=1), dict(width=1080, height=1920),
                    n, 10*n, 10*n+10, [[[.1, top, .9, top+.04]]], edition, True)
    tasks = [shot(1, .1), shot(2, .7), shot(3, .7, "keep_audio")]
    assert [s.eligible_for_remote() for s in tasks] == [False, True, False]
    calls = []
    monkeypatch.setattr(batch, "work", lambda task, root, gpu, qa, provider: calls.append((task.number, provider)))
    monkeypatch.setattr(batch.shutil, "disk_usage", lambda _: SimpleNamespace(free=100*10**9))
    assert batch.run(tasks, tmp_path) == []
    assert calls == [(1, None), (2, None), (3, None)]
    calls.clear()
    with pytest.raises(ValueError):
        batch.run(tasks, tmp_path, object(), (3, 1))
    assert not calls
    provider = object()
    assert batch.run(tasks, tmp_path, provider, (3, 2)) == []
    assert sorted(calls) == [(1, None), (2, provider), (3, None)]


def test_clean_color_demo_requires_all_silent_children_and_omits_speaker():
    from app.services.clip_catalog import clean_color_demo
    parent = media.Piece("parent", 0, 40, "", None)
    children = [
        lib.Entry("shot", i+1, i+1, start, start+10,
                  dict(name=str(i), profile=dict(speech=i == 3, copies=[
                      dict(start=start, end=start+10, token="sample", offset=start)])),
                  True, [(parent, start, start+10)]) for i, start in enumerate(range(0, 40, 10))]
    profile = dict(name="三色并排_左右对比_试涂融合_指眼下", category="校色原理", speech=True,
                   features=["对比", "眼下"], terms=[], uses=["校色原理"], groups=[], subtype=None)
    group = lib.Entry("demo", 1, 4, 0, 40, dict(name=profile["name"], profile=profile),
                      True, [(parent, 0, 40)], children)
    items = [*children, group]
    files = [media.Piece(str(n), n, n+10, "", n, "silent") for n in range(0, 40, 10)]
    lib._apply_editions(items, files[:2])
    clean_color_demo(items)
    assert items[-1] is group
    lib._apply_editions(items, files)
    clean_color_demo(items)
    clean_color_demo(items)
    assert len(items) == 6 and group.original and children[-1].original
    demo = items[-1]
    assert not demo.original and demo.end == 30 and demo.children == children[:3]
    assert not demo.data["profile"]["speech"] and "眼下" not in demo.data["search_terms"]
    assert [c["end"] for c in demo.data["profile"]["copies"]] == [10, 20, 30]


def test_production_disables_external_trials():
    from app.config import Settings
    config = Settings(APP_ENV="production", CLIP_CLEAN=True, CLIP_LAB_DEV=True,
                      FERNET_KEY="testing", JWT_SECRET_KEY="testing")
    assert not config.CLIP_CLEAN and not config.CLIP_LAB_DEV


def test_cloud_result_with_missing_frames_or_audio_is_rejected(tmp_path, monkeypatch):
    from scripts.clip_dev_mediakit import normalize
    muted, received = tmp_path/"muted.mp4", tmp_path/"received.mp4"
    expected = dict(frame_pts=[0, 1, 2], end_pts=3, time_base=[1, 30], has_audio=False)
    for invalid in (dict(expected, has_audio=True), dict(expected, frame_pts=[0, 1]),
                    dict(expected, frame_pts=[0, 1, 3], end_pts=4)):
        monkeypatch.setattr(engine, "_index", lambda p: expected if p == muted else invalid)
        with pytest.raises(ValueError):
            normalize(muted, received, tmp_path/"publish.mp4")


def test_uncertain_cloud_submission_cannot_resend(scene, tmp_path, monkeypatch):
    from app.config import settings
    from app.services import clip_volcengine
    from scripts.clip_dev_mediakit import process
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    monkeypatch.setattr(settings, "CLIP_CLEAN", True)
    monkeypatch.setattr(engine, "_index", lambda _: {"has_audio": False})
    monkeypatch.setattr(clip_volcengine, "_key", lambda *_: "offline")
    monkeypatch.setattr(clip_volcengine, "_submit", lambda *_: pytest.fail("duplicate upload"))
    (tmp_path/"request").write_text("unconfirmed", encoding="ascii")
    with pytest.raises(ValueError, match="阻止再次上传"):
        process(tmp_path/"input.mp4", tmp_path/"output.mp4", tmp_path)


@pytest.mark.parametrize("name,edition,sound", [("试涂", "silent", False), ("未分类", "keep_audio", True)])
def test_no_text_shot_skips_networks_and_respects_audio_policy(
        scene, db_session, tmp_path, ffmpeg, name, edition, sound):
    import json
    from scripts.clip_library_clean import work
    source, rev = scene
    info = sample(ffmpeg, tmp_path, source, rev)
    original = media.Piece("sample.mp4", 0, 474, "test", None)
    start, end = rev.cuts[:2]
    item = lib.Entry("shot", 2, 2, start, end, dict(name=name, category=[name]),
                     True, [(original, start, end)])
    lib.publish(db_session, source, rev, media.clock(info), [item])
    db_session.commit()
    shot = Shot(source, rev, info, 2, start, end, [[] for _ in range(end-start)], edition, False)
    qa = SimpleNamespace(run=lambda _: json.dumps(dict(rows=[], dark=1)))
    with pytest.raises(ValueError, match="质检未通过"):
        work(shot, tmp_path, None, qa)
    query = select(ClipJob).filter_by(kind=media.SHOT_JOB)
    assert not db_session.scalar(query)
    qa.run = lambda _: json.dumps(dict(rows=[], dark=0))
    work(shot, tmp_path, None, qa)
    job = db_session.scalar(query)
    assert job.result["edition"] == edition and job.result["method"] == "no-overlay"
    assert engine._index(tmp_path/job.result["root"]/"clean.mp4")["has_audio"] == sound
