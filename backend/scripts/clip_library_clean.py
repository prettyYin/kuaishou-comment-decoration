"""Development backfill for already catalogued single shots. No cloud by default.

Run in backend with the lab interpreter. The existing library scanner publishes verified jobs.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

import clip_local


@dataclass
class Shot:
    source: object
    revision: object
    info: dict
    number: int
    start: int
    end: int
    lanes: list
    edition: str
    bt709: bool

    @property
    def key(self):
        return self.source.id, self.number

    @property
    def folder(self):
        return f"{self.source.id}-v{self.revision.version}-{self.start}-{self.end}"

    @property
    def fps(self):
        pts = self.info["frame_pts"] + [self.info["end_pts"]]
        steps = {pts[i+1]-pts[i] for i in range(self.start, self.end)}
        if len(steps) != 1:
            raise ValueError("可变帧率镜头待复核")
        return str(1 / (steps.pop() * Fraction(*self.info["time_base"])))

    def eligible_for_remote(self):
        boxes = [box for line in self.lanes for box in line]
        return (self.edition == "silent" and bool(boxes)
                and all(.50 <= box[1] < box[3] <= .92 for box in boxes)
                and max(self.info["height"], self.info["width"]) <= 1920)


def collect(ids):
    from app import database
    from app.models import ClipAsset as A, ClipJob, ClipSource, ClipRevision
    from app.services import clip_clean, clip_engine as engine, clip_originals
    from app.services.clip_lab_storage import media_path
    from app.services.clip_library_media import SHOT_JOB, clean_root, shot_edition, stamp

    tasks = []
    with database.SessionLocal() as db:
        for sid in sorted(set(ids)):
            source = db.get(ClipSource, sid)
            if not source or source.deleted_at:
                raise ValueError("成片不存在")
            revision = db.scalar(select(ClipRevision).filter_by(source_id=sid, version=source.version))
            if not revision:
                raise ValueError("缺少当前修订")
            work = media_path(source.work_key)
            info = engine._load_index(work)
            stream = engine._probe(media_path(source.storage_key), "-select_streams", "v:0",
                                   "-show_entries", "stream=color_space,color_transfer")["streams"][0]
            if stream.get("color_transfer") in ("smpte2084", "arib-std-b67"):
                raise ValueError("HDR 需要单独核对")
            rows = json.loads((work/"script-v1"/"screen.json").read_bytes())
            if not rows:
                raise ValueError("缺少有效画面文字检测结果")
            lanes = clip_clean.plan_regions(rows, info["frame_times_ms"], revision.cuts)
            takes = [r for r in clip_originals.ranges(db, source, revision) if r.kind == "one_take"]
            bounds = [0, *revision.cuts, info["frame_count"]]
            done = set()
            for job in db.scalars(select(ClipJob).filter_by(source_id=sid, revision_id=revision.id,
                                                            kind=SHOT_JOB, status="ready")):
                try:
                    edition = shot_edition(job, source, revision, bounds)
                    path = media_path(clean_root(job, source, revision) + "/clean.mp4")
                    if path.is_file() and job.result.get("stamp") == stamp(path):
                        done.add((job.result["start"], job.result["end"], edition))
                except (OSError, ValueError):
                    continue
            for num, a, b, name, category, profile in db.execute(
                select(A.first_shot, A.start_frame, A.end_frame, A.name, A.category, A.profile)
                .where(A.active.is_(True), A.deleted_at.is_(None), A.kind == "shot",
                       A.revision_id == revision.id, A.source_id == source.id, A.original.is_(True))
                .order_by(A.start_frame)
            ):
                if category == "人物讲解" or (profile or {}).get("speech"):
                    continue
                if any(t.start_frame < b and a < t.end_frame for t in takes):
                    continue
                edition = "keep_audio" if name == "未分类" else "silent"
                if (a, b, edition) in done or [a, b] != bounds[num-1:num+1]:
                    continue
                tasks.append(Shot(source, revision, info, num, a, b, lanes[a:b], edition,
                                  stream.get("color_space") == "bt709"))
        db.expunge_all()
    return tasks


def child_env():
    # Do not forward service, database or developer credentials to inference tools.
    names = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE", "APPDATA",
             "LOCALAPPDATA", "PROGRAMDATA", "COMSPEC", "SYSTEMDRIVE", "HOMEPATH", "HOMEDRIVE",
             "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    return dict(env, PYTHONUTF8="1", PYTHONUNBUFFERED="1")


class Processor:
    def __init__(self, binary, module, *params):
        self.command = [str(binary), "-B", "-m", module, *params]
        self.proc = None
        self.lock = threading.Lock()

    def run(self, payload):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                self.proc = subprocess.Popen(self.command, cwd=clip_local.ROOT, env=child_env(),
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             text=True, encoding="utf8")
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
            response = self.proc.stdout.readline().strip()
            if not response:
                raise RuntimeError("本地处理进程中断")
            return response

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()


def publish(shot, output, method, qa):
    """Validate before publishing, and recheck the revision at the transaction boundary."""
    from app import database
    from app.models import ClipJob, ClipSource, ClipAsset as A
    from app.services import clip_clean, clip_originals
    from app.services.clip_lab_storage import media_path
    from app.services.clip_library_media import SHOT_JOB, clock, stamp, verify

    expected = clock(shot.info)[shot.start:shot.end+1]
    sound = shot.edition == "keep_audio" and shot.info["has_audio"]
    info = verify(output, expected, sound)
    if any(info[k] != shot.info[k] for k in ("width", "height")):
        raise ValueError("成品尺寸不符")
    check = json.loads(qa.run(str(output)))
    if not check or check["dark"] or any(clip_clean.overlay(r) for r in check["rows"]):
        raise ValueError("质检未通过，保留文件待复核")
    sid, num = shot.key
    root = f"Clean/{sid}/v{shot.revision.version}/{uuid4().hex}"
    target = media_path(root + "/clean.mp4")
    target.parent.mkdir(exist_ok=False, parents=True)
    shutil.copyfile(output, target)
    verify(target, expected, sound)
    with database.SessionLocal.begin() as db:
        current = db.scalar(select(ClipSource).where(ClipSource.id == sid).with_for_update())
        if (not current or current.deleted_at or current.version != shot.revision.version
                or current.content_sha256 != shot.source.content_sha256):
            raise ValueError("来源修订已变化")
        if any(t.kind == "one_take" and t.start_frame < shot.end and shot.start < t.end_frame
               for t in clip_originals.ranges(db, current, shot.revision)):
            raise ValueError("原料已改为一镜到底")
        active = db.execute(select(A.name, A.category, A.profile).where(
            A.active.is_(True), A.deleted_at.is_(None), A.kind == "shot", A.source_id == sid,
            A.revision_id == shot.revision.id, A.start_frame == shot.start, A.end_frame == shot.end
        )).one_or_none()
        if (not active or active.category == "人物讲解" or (active.profile or {}).get("speech")
                or (active.name == "未分类") != (shot.edition == "keep_audio")):
            raise ValueError("原料范围或保护规则已变化")
        rec = dict(schema=1, source_hash=current.content_sha256, shot=num, start=shot.start,
                   end=shot.end, edition=shot.edition, checked=True, stamp=stamp(target),
                   root=root, method=method, count=1)
        db.add(ClipJob(source_id=sid, created_by=shot.revision.created_by, revision_id=shot.revision.id,
                       kind=SHOT_JOB, status="ready", progress=100, result=rec))


def work(shot, cache, gpu, qa, remote=None):
    from app.services import clip_engine as engine
    from app.services.clip_lab_storage import media_path
    from app.services.clip_library_media import clock, verify
    source = media_path(shot.source.storage_key)
    folder = cache/shot.source.content_sha256/shot.folder
    folder.mkdir(exist_ok=True, parents=True)
    output = folder/("remote.mp4" if remote else "keep.mp4" if shot.edition == "keep_audio" else "local.mp4")
    method = "external-dev" if remote else "propainter" if any(shot.lanes) else "no-overlay"
    if not output.exists():
        if remote:
            if not shot.eligible_for_remote():
                raise ValueError("该镜头不适用开发通道")
            muted = folder/"input.mp4"
            if not muted.exists():
                engine._encode(source, dict(shot.info, has_audio=False), shot.start, shot.end, muted)
            verify(muted, clock(shot.info)[shot.start:shot.end+1], False)
            remote(muted, output, folder)
        else:
            silent = folder/(uuid4().hex+".mp4")
            if any(shot.lanes):
                payload = dict(ffmpeg=engine._tool("ffmpeg"), source=str(source), start=shot.start,
                               end=shot.end, lanes=shot.lanes, fps=shot.fps, bt709=shot.bt709, out=str(silent))
                if gpu.run(payload) != "ok":
                    raise RuntimeError("本地推理未完成")
            else:
                engine._encode(source, dict(shot.info, has_audio=False), shot.start, shot.end, silent)
            if shot.edition == "keep_audio" and shot.info["has_audio"]:
                first = shot.info["frame_pts"][shot.start]
                end = (shot.info["frame_pts"]+[shot.info["end_pts"]])[shot.end]
                mixed = folder/(uuid4().hex+".mp4")
                engine._run([engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts",
                             "-i", str(silent), "-i", str(source), "-map", "0:v:0",
                             "-c:v", "copy", *engine._audio_trim(shot.info, first, end, 1), str(mixed)])
                mixed.replace(output)
            else:
                silent.replace(output)
    publish(shot, output, method, qa)


@contextmanager
def exclusive(root):
    # Windows kernel locks are released if the batch process exits unexpectedly.
    import msvcrt
    root.mkdir(parents=True, exist_ok=True)
    with (root/"library-clean.lock").open("a+b") as file:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def run(tasks, cache, remote=None, remote_key=None):
    pp = clip_local.STATE/"pp-lab"
    failures = []
    with ExitStack() as stack:
        gpu = Processor(pp/"env/Scripts/python.exe", "scripts.clip_paint_shots", str(pp/"repo"))
        qa = Processor(os.getenv("CLIP_OCR_PYTHON", "E:/Environment/ocr-venv/Scripts/python.exe"),
                       "scripts.clip_verify_shots")
        stack.callback(gpu.close)
        stack.callback(qa.close)

        def lane(batch, provider):
            for shot in batch:
                if (cache/"pause").exists():
                    print("暂停，重新执行可跳过已完成镜头", flush=True)
                    break
                if min(shutil.disk_usage(cache).free, shutil.disk_usage(clip_local.MEDIA).free) < 20*10**9:
                    raise RuntimeError("磁盘剩余不足 20 GB")
                try:
                    work(shot, cache, gpu, qa, provider)
                    print("ready", *shot.key, flush=True)
                except Exception as error:
                    failures.append(shot.key)
                    # Do not include request bodies, URLs or credentials in worker logs.
                    reason = str(error) if type(error) is ValueError else type(error).__name__
                    print("review", *shot.key, reason, flush=True)

        local = [s for s in tasks if s.key != remote_key]
        external = [s for s in tasks if s.key == remote_key]
        if external and (not remote or len(external) != 1 or not external[0].eligible_for_remote()):
            raise ValueError("指定镜头不适合开发期云端处理")
        with ThreadPoolExecutor(max_workers=2) as pool:
            cloud = pool.submit(lane, external, remote)
            lane(local, None)
            cloud.result()
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=int, action="append", required=True)
    parser.add_argument("--shot", type=int, action="append", help="Limit one source to selected shots")
    parser.add_argument("--run", action="store_true", help="Default is a dry run")
    parser.add_argument("--dev-upload-shot", metavar="SOURCE:SHOT",
                        help="Explicitly approve only this single muted shot for billed development upload")
    args = parser.parse_args()
    if os.getenv("APP_ENV", "development") != "development":
        parser.error("This command is for the local development lab only")
    if args.shot and len(args.source) != 1:
        parser.error("--shot needs exactly one --source")
    clip_local.configure()
    remote = key = None
    if args.dev_upload_shot:
        from scripts.clip_dev_mediakit import process
        remote = process
        key = tuple(map(int, args.dev_upload_shot.split(":")))
        if len(key) != 2 or key[0] not in args.source:
            parser.error("invalid source:shot")
    cache = Path(os.getenv("CLIP_SHOT_CACHE", "D:/HongMaiCache/library-clean"))
    with ExitStack() as stack:
        if args.run:
            stack.enter_context(exclusive(clip_local.STATE))
        tasks = [s for s in collect(args.source) if not args.shot or s.number in args.shot]
        print("pending", len(tasks), "remote", [s.key for s in tasks if s.key == key], flush=True)
        if not args.run:
            for sid in sorted(set(args.source)):
                print("source", sid, "pending shots", [s.number for s in tasks if s.source.id == sid])
            return
        cache.mkdir(parents=True, exist_ok=True)
        failures = run(tasks, cache, remote, key)
        print("finished; review", failures, flush=True)
        if failures:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
