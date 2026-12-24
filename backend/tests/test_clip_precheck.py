"""Precheck API, FFmpeg and handoff regression checks without model downloads."""
import json

import pytest

from app import clip_worker
from app.config import settings
from app.models import ClipJob
from app.services import clip_precheck as precheck
from app.services.clip_lab_storage import media_path
from app.services.precheck_render import Edit, validate
from test_clip_engine import _decoded_colors, _source, ffmpeg
from test_clip_remix import API, pair, scene
from test_clip_studio import payload

ROOT = API + "/precheck"


def test_ocr_runs_keep_separate_boxes_and_times():
    def line(y):
        return dict(text="销量第一", confidence=.9, box=dict(x=.2, y=y, width=.5, height=.05))

    result = precheck.screen_lines({"interval": .5, "frames": [
        {"time": 0, "lines": [line(.4), line(.65)]}, {"time": .5, "lines": [line(.4)]},
        {"time": 1, "lines": []}, {"time": 1.5, "lines": [line(.4)]}]}, 1.8)
    assert [(r["start"], r["end"]) for r in result] == [(0, 1), (0, .5), (1.5, 1.8)]


@pytest.mark.parametrize("plan", [
    [Edit(action="mute", start=1, end=1.2)],
    [Edit(action="caption", start=1, end=2)],
    [Edit(action="cut", start=0, end=3)],
    [Edit(action="mask", start=2.9, end=3.1)],
    [Edit(action="shot", start=1, end=2, offset=1.5)],
    [Edit(action="mask", start=1, end=2), Edit(action="cut", start=1.5, end=3)],
])
def test_invalid_edits(plan):
    with pytest.raises(ValueError):
        validate(plan, dict(duration=3, audio=False), [])


def test_upload_render_and_rescan(ffmpeg, tmp_path, client, super_admin_headers, operator_headers, monkeypatch):
    monkeypatch.setenv("CLIP_OCR_PYTHON", str(tmp_path / "missing"))
    original = _source(ffmpeg, tmp_path, [0]*30+[1]*30+[2]*30)
    raw = original.read_bytes()
    files = {"video": ("../movie.mp4", raw, "video/mp4")}
    h = super_admin_headers
    assert client.post(ROOT+"/analyze", files=files).status_code in (401,403)
    assert client.post(ROOT+"/analyze", headers=operator_headers, files=files).status_code == 403
    assert client.post(ROOT+"/analyze", headers=h, files=files, data={"output_id": 1}).status_code == 422
    assert client.post(ROOT+"/analyze", headers=h, data={"source":str(original)}).status_code == 422
    bad = client.post(ROOT+"/analyze", headers=h, files={"video":("bad.mp4",b"not a movie")})
    assert bad.status_code == 422
    info = client.post(ROOT+"/analyze", headers=h, files=files).json()
    assert info["duration"] == 3 and not info["audio"] and "RapidOCR" in info["warnings"][0]
    edits = [dict(action="shot", start=0,end=1,offset=2),dict(action="cut",start=1,end=2)]
    result = client.post(ROOT+"/render", headers=h, files=files, data={"plan":json.dumps(edits)})
    assert result.status_code == 200, result.text[:300]
    assert "no-store" in result.headers["cache-control"]
    output = tmp_path/"render.mp4"
    output.write_bytes(result.content)
    assert _decoded_colors(ffmpeg, output) == [2]*60
    assert original.read_bytes() == raw
    recheck = client.post(ROOT+"/analyze", headers=h, files={"video":("v2.mp4",result.content)})
    assert recheck.json()["duration"] == 2
    for plan in [[], [{"action":"mask","start":0,"end":2,"path":"x"}], [{"action":"cut","start":2,"end":3.2}]]:
        assert client.post(ROOT+"/render",headers=h,files=files,data={"plan":json.dumps(plan)}).status_code == 422


def test_output_handoff_and_export_revalidate(pair, db_session, client, super_admin_headers, operator_headers, monkeypatch):
    source, _, _ = pair
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    monkeypatch.setenv("CLIP_OCR_PYTHON", "missing")
    monkeypatch.setattr(precheck.clip_voice, "_transcript", lambda _: [(0, 1, "最好"), (1, 2, "第一步")])
    h = super_admin_headers
    base = API + f"/studio/{source.id}"
    initial = client.post(base+"/plan",headers=h,json={"trial":True}).json()
    key = client.post(base+"/batches",headers=h,json=payload(initial)).json()["ids"][0]
    assert clip_worker.process_one()
    db_session.expire_all()
    job = db_session.get(ClipJob,key)
    assert job.status == "ready"
    original = media_path(job.result["folder"]+"/movie.mp4")
    raw = original.read_bytes()
    data = {"output_id": key}
    assert client.post(ROOT+"/analyze",headers=operator_headers,data=data).status_code in (403,404)
    r = client.post(ROOT+"/analyze",headers=h,data=data)
    assert r.status_code == 200, r.text
    assert [line["text"] for line in r.json()["lines"]] == ["最好","第一步"]
    data["plan"] = json.dumps([dict(action="mute",start=0,end=1),dict(action="caption",text="试用",start=0,end=1)])
    r = client.post(ROOT+"/render",headers=h,data=data)
    assert r.status_code == 200 and r.content[4:8]==b"ftyp"
    assert original.read_bytes()==raw
    original.write_bytes(raw+b"x")
    assert client.post(ROOT+"/render",headers=h,data=data).status_code == 409
