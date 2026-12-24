"""Scope, deletion, opening locks and caption safeguards, without live data or models."""
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import select

from app.models import ClipAsset, ClipSource
from app.services import clip_captions as captions, clip_studio
from test_clip_remix import API, ffmpeg, pair, scene


def test_delete_scope_and_isolation(pair, db_session, client, super_admin_headers, operator_headers):
    source, donor, _ = pair
    db = db_session
    h = super_admin_headers
    assets = list(db.scalars(select(ClipAsset).filter_by(source_id=donor.id, active=True)))
    assert len(assets) > 2
    a, b, *other = assets
    urls = [(API+"/assets/delete", [a.id, b.id]), (API+"/sources/delete", [source.id, donor.id])]
    for url, ids in urls:
        assert client.post(url, headers=operator_headers, json={"ids": ids}).status_code in (403, 404, 409)
        assert client.post(url, headers=h, json={"ids": [*ids, -1]}).status_code == 409
    assert client.get(API+f"/assets/{a.id}", headers=h).status_code == 200
    assert client.post(urls[1][0], headers=h, json={"ids": urls[1][1]}).json() == {"deleted": 2}
    assert donor.id not in [r["id"] for r in client.get(API+"/sources", headers=h).json()["items"]]
    assert client.get(API+f"/assets/{a.id}", headers=h).status_code == 200
    assert client.post(urls[0][0], headers=h, json={"ids": [a.id, a.id, b.id]}).json() == {"deleted": 2}
    assert client.get(API+f"/assets/{a.id}", headers=h).status_code == 404
    assert client.get(API+f"/assets/{other[0].id}", headers=h).status_code == 200
    db.expire_all()
    assert db.get(ClipSource, donor.id).deleted_at is None
    assert not db.get(ClipAsset, a.id, execution_options={"include_deleted": True}).active


def test_outer_opening_and_original_script():
    hero = NS(first_shot=1, last_shot=3, kind="kol", start_frame=0, end_frame=100)
    main = NS(ranges=[hero], revision=NS(cuts=[10, 50, 100]))
    entry = NS(start=0, end=10, data={"name": "单镜"})
    opening, = clip_studio.with_opening(main, [], [entry])
    assert opening["key"] == "0-100"
    assert opening["frames"] == [0, 10, 50, 100]
    assert clip_studio.with_opening(main, [opening], [entry]) == [opening]
    main.ranges = []
    assert clip_studio.with_opening(main, [], [entry])[0]["key"] == "0-10"


def test_cues_and_ass(tmp_path):
    lines = [
        dict(start_ms=0, end_ms=300, text="原画面"),
        dict(start_ms=400, end_ms=1800, text="旧句", edit="改稿"),
        dict(start_ms=600, end_ms=1500, text="水印", origin="screen"),
        dict(start_ms=600, end_ms=1500, text="音乐", is_speech=False),
        dict(start_ms=1700, end_ms=2100, text=r"末句{\an9}"),
    ]
    cues = captions.spoken(lines, [NS(start_ms=500, end_ms=1100, replacement=True),
                                  NS(start_ms=1100, end_ms=2000, replacement=True)])
    assert len(cues) == 2 and cues[0] == [400, 1700, "改稿", "旧句"]
    dest = tmp_path/"voice.ass"
    captions.script(tmp_path, cues, dest, 1080, 1920)
    text = dest.read_text(encoding="utf-8")
    assert "改稿" in text and "水印" not in text and "旧句" not in text
    assert r"{\an9}" not in text
    row = dict(start_ms=500, end_ms=1000, box=[.4, .65, .6, .69], text="旧句", confidence=.99)
    assert captions.reference([row, dict(row, text="商标", box=[.1, .05, .9, .12])], cues[0]) == row


def test_paint_must_pass_recheck(tmp_path, monkeypatch):
    import json
    path = tmp_path / "piece.mp4"
    path.touch()
    row = dict(text="旧字幕", box=[.25, .72, .75, .77], confidence=.96, frame=0)
    detections = [[], [row], [row]]
    detector = NS(run=lambda _: json.dumps(dict(rows=detections.pop(0), dark=0)))
    calls = []
    painter = NS(run=lambda data: calls.append(data) or "ok")
    info = dict(frame_count=2, frame_pts=[0, 1], end_pts=2, time_base=[1, 30])
    monkeypatch.setattr(captions.media, "_published_index", lambda *_: info)
    monkeypatch.setattr(captions.engine, "_index", lambda *_: info)
    monkeypatch.setattr(captions.engine, "_tool", lambda *_: "ffmpeg")
    assert not captions.clean(path, 0, 2, tmp_path/"tmp.mp4", detector, painter)
    assert not calls
    with pytest.raises(ValueError, match="停止叠字"):
        captions.clean(path, 0, 2, tmp_path/"tmp.mp4", detector, painter)
    assert len(calls) == 1 and all(calls[0]["lanes"])
