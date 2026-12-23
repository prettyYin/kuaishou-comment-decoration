"""Offline end-to-end checks for the smart remix workflow."""
import io
import zipfile

from sqlalchemy import select

from app import clip_worker
from app.config import settings
from app.models import ClipJob
from app.models.clip_studio import ClipOutput, ClipPlacement
from app.services import clip_remix_media
from test_clip_remix import API, ffmpeg, pair, scene

ROOT = API + "/studio"


def payload(data, count=1, **extra):
    plan = data["plan"]
    return dict(selection={str(r["start_frame"]): [r["replacement"]["asset_id"], r["replacement"]["segment"]]
                           for r in plan["positions"] if r["replacement"]}, version=data["version"],
                token=plan["token"], trial=plan["trial"], count=count, **extra)


def test_studio_batches(pair, client, db_session, super_admin_headers, operator_headers, monkeypatch):
    s, donor, root = pair
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    h, db = super_admin_headers, db_session
    url = ROOT + f"/{s.id}"
    assert client.post(url+"/plan", headers=operator_headers, json={}).status_code in (403, 404)

    def post(path, data, status=200):
        result = client.post(path if path.startswith(API) else url+path, headers=h, json=data)
        assert result.status_code == status, result.text[:500]
        return result.json()

    initial = post("/plan", {"trial": True})
    assert [c for _, c in initial["capacity"]] == [1, 2]
    assert initial["choices"] == [0, 120]
    assert len(initial["tree"]) == 3
    assert initial["plan"]["replaced"] == 2
    post("/locks", dict(key="0-60", version=0))
    post("/locks", dict(key="0-60", version=0, remove=True), 409)
    locked = post("/plan", {})
    assert locked["choices"] == [120] and locked["pinned"] == [0]
    post("/batches", payload(initial), 409)
    post("/locks", dict(version=1, remove=True, confirm=True))
    initial = post("/plan", {"trial": True})
    assert "最多可生成 1 条" in post("/batches", payload(initial, 2), 409)["detail"]
    levels = [u for u, _ in initial["capacity"]]
    batch = post("/batches", payload(initial, 3, interval=levels))
    a, b, c = batch["ids"]
    assert not post("/plan", {})["capacity"]
    post(ROOT+f"/outputs/{c}/cancel", {})
    assert len(post("/plan", {})["capacity"]) == 1
    assert clip_worker.process_one()
    assert clip_worker.process_one()
    db.expire_all()
    out = db.get(ClipOutput, a)
    assert db.get(ClipJob, a).status == "ready", db.get(ClipJob, a).error
    assert out.filename.endswith("遮瑕液(红脉工坊)-1.mp4")
    assert db.get(ClipOutput, b).filename.endswith("-2.mp4")
    records = client.get(ROOT+"/outputs", headers=h).json()["items"]
    assert [v["id"] for v in records] == [c, b, a]
    assert all(v["trial"] for v in records)
    first = client.post(API+f"/remixes/{a}/exports", headers=h)
    assert first.content[4:8] == b"ftyp"
    archive = client.post(ROOT+"/outputs/zip", headers=h, json=dict(ids=[a, b]))
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        assert z.read(out.filename) == first.content and len(z.namelist()) == 2
    def charged():
        return list(db.scalars(select(ClipPlacement).where(ClipPlacement.output_id == a)))
    assert len(charged()) == 4
    assert client.post(API+f"/remixes/{a}/exports", headers=h).content == first.content
    assert len(charged()) == 4
    view = post(f"/plan?result={a}", {"trial": True})
    key = view["tree"][0]["children"][0]["key"]
    assert key == "0-60/0-20"
    post("/locks", dict(version=2, key=key, job=a))
    post("/locks", dict(version=3, key="0-60", job=a))
    post("/locks", dict(version=4, key="0-60", remove=True))
    restored = post("/plan", {"trial": True})
    assert restored["pins"][0]["key"] == key and restored["pinned"] == [0]
    post(ROOT+"/outputs/delete", dict(ids=[a]))
    assert client.get(API+f"/remixes/{a}/preview", headers=h).status_code == 404
    assert len(charged()) == 4
    same = post("/plan", {"trial": True})
    assert same["plan"]["replaced"] == 2
    new = post("/batches", payload(same))["ids"][0]
    assert clip_worker.process_one()
    db.expire_all()
    assert db.get(ClipOutput, new).filename.endswith("-3.mp4")
    assert db.get(ClipOutput, new).details["pictures"] == out.details["pictures"]


def test_studio_failure_retry(pair, client, db_session, super_admin_headers, monkeypatch):
    s = pair[0]
    url, h = ROOT + f"/{s.id}", super_admin_headers
    plan = client.post(url+"/plan", headers=h, json={}).json()
    job = client.post(url+"/batches", headers=h, json=payload(plan)).json()["ids"][0]
    with monkeypatch.context() as patch:
        def fail(*args):
            raise ValueError("测试失败")
        patch.setattr(clip_remix_media, "process", fail)
        assert clip_worker.process_one()
    db_session.expire_all()
    assert db_session.get(ClipOutput, job).reservation is None
    assert not db_session.scalar(select(ClipPlacement))
    assert client.post(ROOT+f"/outputs/{job}/retry", headers=h, json={}).is_success
    assert clip_worker.process_one()
    db_session.expire_all()
    assert db_session.get(ClipJob, job).status == "ready"
    assert db_session.scalar(select(ClipPlacement))
