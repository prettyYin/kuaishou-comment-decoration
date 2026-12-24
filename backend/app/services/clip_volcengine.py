"""Fire-and-poll AI MediaKit jobs. The Ark key only accesses the model catalog."""
from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from typing import NamedTuple
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app import database
from app.config import settings
from app.core.crypto import encrypt_json
from app.services import clip_clean
from app.services.clip_engine import (
    _INPUT_OPTIONS, _audio_trim, _encode, _index, _load_index, _run, _tool,
)
from app.services.clip_lab_storage import media_path
from app.services.kuaishou_oauth import (
    get_credential_record, get_decrypted_credential, save_encrypted_credential,
)

MEDIA = "https://mediakit.cn-beijing.volces.com/api/v1"
ARK_MODELS = "https://ark.cn-beijing.volces.com/api/v3/models"
PROVIDERS = {"ark": "clip_volc_ark", "mediakit": "clip_volc_mediakit"}
ENGINE = "mediakit-erase-video-subtitle-pro"
MAX_UPLOAD = 5 * 1024**3


class CloudError(RuntimeError):
    """Only human-readable, secret-free messages may leave this module."""


class RemoteFailure(CloudError):
    """The task reached a terminal error. Only a new confirmed request can retry."""


def output_directory(data: dict | None) -> Path:
    """Require a scoped MediaKit artifact. Older workers sometimes published an analysis index."""
    if (not isinstance(data, dict) or data.get("engine") != ENGINE
            or not isinstance(data.get("root"), str) or not data["root"].startswith("Clean/")
            or "shot" not in data or type(data.get("count")) is not int or data["count"] < 1
            or (data["shot"] is not None and (
                type(data["shot"]) is not int or data["shot"] < 1 or data["count"] != 1))):
        raise CloudError("去字幕任务记录不完整，无法定位成品，请核对原任务")
    names = ["clean.mp4"]
    if data["shot"] is None:
        names.extend(["preview.mp4", "clips.zip"])
    try:
        folder = media_path(data["root"])
        if (folder.is_relative_to(media_path("Clean"))
                and all((folder / name).is_file() and (folder / name).stat().st_size for name in names)):
            return folder
    except (ValueError, OSError):
        pass
    raise CloudError("本机缺少去字幕成品，请核对原任务或恢复文件")


def status(db, service: str) -> dict:
    record = get_credential_record(db, PROVIDERS[service])
    if not record:
        return {"configured": False}
    return {"configured": True, "verified_at": record.meta.get("verified_at"),
            "seed_visible": record.meta.get("seed_visible")}


def _key(db, service: str) -> str:
    try:
        data, _ = get_decrypted_credential(db, PROVIDERS[service])
    except ValueError:
        raise CloudError("无法读取本机密钥，请重新配置") from None
    if not data.get("key"):
        raise CloudError("请先配置对应服务的 API Key")
    return data["key"]


def _call(key: str, url: str, body: dict | None = None) -> dict:
    # Only fixed API endpoints receive bearer credentials. Never echo a response
    # body, signed media URL or HTTP exception to logs/job status.
    try:
        with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
            r = client.request("GET" if body is None else "POST", url, json=body,
                               headers={"Authorization": f"Bearer {key}"})
        if r.status_code in (401, 403):
            raise CloudError("密钥无效或没有对应服务的权限，请核对密钥来源与服务授权")
        if r.status_code == 429:
            raise CloudError("火山引擎请求频率受限，请稍后重试")
        if r.status_code == 402:
            raise CloudError("请在火山引擎控制台核对余额和服务状态")
        if not r.is_success:
            raise CloudError(f"火山引擎请求失败（HTTP {r.status_code}），请检查开通状态和权限")
        data = r.json()
        if not isinstance(data, dict) or data.get("success") is False:
            raise CloudError("火山引擎未接受请求，请检查服务权限、配额和视频规格")
        return data
    except httpx.HTTPError:
        raise CloudError("暂时无法连接火山引擎，请检查网络后重试") from None
    except ValueError:
        raise CloudError("火山引擎响应异常，请稍后重试") from None


def upload_ticket(key: str) -> dict:
    result = _call(key, MEDIA + "/tools-sync/request-media-upload-url", {}).get("result")
    if (not isinstance(result, dict) or result.get("method") != "PUT"
            or not isinstance(result.get("file_id"), str) or not result["file_id"]
            or not isinstance(result.get("upload_url"), str) or not result["upload_url"]):
        raise CloudError("未取得 MediaKit 上传凭证，请检查媒体上传权限")
    return result


def verify(db, service: str, user_id: int, value: str | None) -> dict:
    key = value.strip() if value is not None else _key(db, service)
    if not re.fullmatch(r"[!-~]{8,2048}", key):
        raise CloudError("请粘贴完整的 API Key，不要包含空格或 Bearer 前缀")
    meta = {"verified_at": datetime.now(timezone.utc).isoformat()}
    if service == "ark":
        models = _call(key, ARK_MODELS).get("data")
        if not isinstance(models, list):
            raise CloudError("方舟模型列表不可用，请检查密钥权限")
        meta["seed_visible"] = any("doubao-seed-2-0-lite" in str(m.get("id", "")).lower()
                                   for m in models if isinstance(m, dict))
    else:
        upload_ticket(key)  # No PUT, media, inference or erase task during setup.
    save_encrypted_credential(db, provider=PROVIDERS[service], payload={"key": key}, meta=meta,
                              updated_by=user_id, merge_existing=False)
    return status(db, service)


def forget(db, service: str, user_id: int) -> None:
    from app.models.base import mark_soft_deleted, utcnow_naive
    row = get_credential_record(db, PROVIDERS[service])
    if row:
        row.encrypted_payload = encrypt_json({})
        row.meta = {}
        mark_soft_deleted(row, user_id, utcnow_naive())
        db.commit()


def transfer(url: str, path: Path, *, upload_headers: list | None = None) -> None:
    # Signed URLs must stay out of automatic HTTP request logs. No redirects.
    upload = upload_headers is not None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not parsed.hostname.endswith((".volcvod.com", ".volcvideo.com", ".volces.com",
                                                 ".volccdn.com", ".bytevod.com"))):
            raise CloudError("未识别的火山媒体域名，已停止传输")
        target = parsed.path + ("?" + parsed.query if parsed.query else "")
        connection = HTTPSConnection(parsed.hostname, timeout=120)
        try:
            if upload:
                headers = {h["key"]: h["value"] for h in upload_headers}
                if any(k.lower() in {"host", "authorization", "content-length", "transfer-encoding"}
                       for k in headers):
                    raise CloudError("媒体上传凭证包含异常的请求头")
                headers["Content-Length"] = str(path.stat().st_size)
                with path.open("rb") as file:
                    connection.request("PUT", target, body=file, headers=headers)
            else:
                connection.request("GET", target)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise CloudError("火山媒体文件传输失败，请检查上传授权或结果有效期")
            if not upload:
                with path.open("xb") as output:
                    while block := response.read(1024**2):
                        if output.tell() + len(block) > MAX_UPLOAD * 2:
                            raise CloudError("云端返回文件过大，已停止下载")
                        output.write(block)
        finally:
            connection.close()
    except (HTTPException, OSError, ValueError, TypeError, KeyError, AttributeError):
        raise CloudError("火山媒体传输中断，请检查网络和本地存储") from None


def _submit(key, path, token):
    if path.stat().st_size > MAX_UPLOAD:
        raise CloudError("静音视频超过 MediaKit 单文件 5 GB 限制，请选单镜")
    ticket = upload_ticket(key)
    transfer(ticket["upload_url"], path, upload_headers=ticket.get("upload_headers") or [])
    file_id = ticket["file_id"]
    if not file_id.startswith("mediakit://"):
        file_id = "mediakit://" + file_id
    data = _call(key, MEDIA + "/tools/erase-video-subtitle-pro", {
        "video_url": file_id, "mode": "Subtitle", "output_encode_mode": "Quality",
        "erase_ratio_location": [{"top_left_x": 0, "top_left_y": 0.50,
                                  "bottom_right_x": 1, "bottom_right_y": 0.92}],
        "client_token": token,
    })
    task = data.get("task_id")
    if not isinstance(task, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", task):
        raise CloudError("未返回有效任务编号，请先核对火山控制台任务记录")
    return task


def _receive(key, task, path):
    for _ in range(720):
        data = _call(key, MEDIA + "/tasks/" + task)
        state = data.get("status")
        if state == "completed":
            result = data.get("result") or {}
            url = result.get("video_url") if isinstance(result, dict) else None
            if not url:
                raise CloudError("任务完成但未返回成片地址，请在火山控制台查看")
            transfer(url, path)
            # Only keep timing data. Signed URLs must never be saved in job results.
            begin, finish = data.get("created_at"), data.get("finished_at")
            timing = {}
            if isinstance(begin, int) and isinstance(finish, int) and 0 < begin <= finish:
                timing["cloud_s"] = finish - begin
            seconds = result.get("duration")
            if isinstance(seconds, (int, float)) and 0 < seconds < 86400:
                timing["duration_s"] = seconds
            return timing
        if state in ("failed", "cancelled", "canceled"):
            raise RemoteFailure("火山引擎任务失败，请在控制台检查视频规格、余额和权限")
        time.sleep(5)
    raise CloudError("云端仍在处理，可以继续查询原任务")


class _ProtectedPlan(NamedTuple):
    intervals: list[list[int]]
    select: str
    remove: str
    insert: str
    clock: list[float]


def _protected_plan(info, cuts, protected):
    """Map between the source clock and an upload containing ordinary frames only."""
    bounds = {0, *cuts, info["frame_count"]}
    pts = [*info["frame_pts"], info["end_pts"]]
    tb = Fraction(*info["time_base"])
    select, remove, insert, clock = [], [], [], []
    last = skipped = 0
    for start, stop in protected:
        if start not in bounds or stop not in bounds or not last <= start < stop:
            raise CloudError("原片保留范围与切点不匹配，未上传")
        clock.extend(float((p - pts[0] - skipped) * tb * 1000) for p in pts[last:start])
        length = pts[stop] - pts[start]
        select.append(f"between(n,{start},{stop-1})")
        remove.append(f"-{length}*gte(PTS-STARTPTS,{pts[stop]-pts[0]})")
        insert.append(f"+{length}*gte(N,{len(clock)})")
        last, skipped = stop, skipped + length
    clock.extend(float((p - pts[0] - skipped) * tb * 1000) for p in pts[last:-1])
    if not clock:
        raise CloudError("全部镜头都保留原片，无需上传")
    return _ProtectedPlan(protected, "+".join(select), "".join(remove), "".join(insert), clock)


def _ordinary_upload(original, info, plan, muted):
    tb = str(Fraction(*info["time_base"]))
    _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-filter_threads", "1",
          *_INPUT_OPTIONS, "-i", str(original), "-map", "0:v:0", "-an", "-vf",
          f"settb={tb},setpts='PTS-STARTPTS{plan.remove}',select='not({plan.select})',"
          "pad=ceil(iw/2)*2:ceil(ih/2)*2",
          "-fps_mode", "passthrough", "-enc_time_base:v", tb, "-c:v", "libx264", "-threads", "2",
          "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-bf", "0",
          "-map_metadata", "-1", "-movflags", "+faststart", str(muted)])
    _check_clock(_index(muted), plan.clock)


def _check_clock(media, expected):
    if media["frame_count"] != len(expected) or any(
        abs(t - wanted) > 3 for t, wanted in zip(media["frame_times_ms"], expected)
    ):
        raise CloudError("视频与预期帧时间不符，已停止自动拆镜，请核对原任务")


def _package(source, revision, work, info, first, end, shot, received, dest, progress, plan=None):
    # Check clocks before applying the saved cuts to returned footage.
    remote = _index(received)
    times = info["frame_times_ms"]
    start = times[first]
    _check_clock(remote, plan.clock if plan else [t-start for t in times[first:end]])
    original = media_path(source.storage_key)
    ffmpeg = [_tool("ffmpeg"), "-nostdin", "-v", "error", "-filter_threads", "1"]
    dest.mkdir()
    if shot is not None:
        pts = info["frame_pts"] + [info["end_pts"]]
        _run([*ffmpeg, "-copyts", *_INPUT_OPTIONS, "-i", str(received),
              *_INPUT_OPTIONS, "-i", str(original), "-map", "0:v:0", "-c:v", "copy",
              *_audio_trim(info, pts[first], pts[end], 1), "-map_metadata", "-1",
              "-movflags", "+faststart", str(dest / "clean.mp4")])
        clip_clean._verify(dest / "clean.mp4", end-first, info["has_audio"])
        return {"engine": ENGINE, "count": 1}
    # Force IDRs on the original cut frames before lossless segment packaging.
    cuts = revision.cuts
    force = ["-force_key_frames", ",".join(f"{times[c]/1000:.8f}" for c in cuts)] if cuts else []
    video = ["-map", "0:v:0", "-vf", "setpts=PTS-STARTPTS"]
    if plan:
        tb = str(Fraction(*info["time_base"]))
        # Restore original frames at their exact timestamps, including VFR and leading spans.
        graph = (f"[0:v:0]settb={tb},setpts='PTS-STARTPTS{plan.insert}',format=yuv420p,setsar=1[clean];"
                 f"[1:v:0]setpts=PTS-STARTPTS,select='{plan.select}',pad=ceil(iw/2)*2:ceil(ih/2)*2,"
                 "format=yuv420p,setsar=1[keep];[clean][keep]interleave=duration=longest[out]")
        # Interleave omits the final packet duration. Restore it in the bitstream time base.
        last = (info["end_pts"] - info["frame_pts"][-1]) * Fraction(*info["time_base"])
        duration = f"setts=duration='if(eq(N,{end-1}),round({last}/TB),DURATION)'"
        video = [*_INPUT_OPTIONS, "-i", str(original), "-filter_complex_threads", "1",
                 "-filter_complex", graph, "-map", "[out]", "-bsf:v", duration]
    _run([*ffmpeg, *_INPUT_OPTIONS, "-i", str(received), *video, "-an", "-fps_mode", "passthrough",
          "-enc_time_base:v", str(Fraction(*info["time_base"])), "-c:v", "libx264",
          "-threads", "3", "-preset", "veryfast", "-crf", "16", "-bf", "0",
          "-pix_fmt", "yuv420p", *force, str(dest / "render.mp4")])
    if plan:
        combined = _index(dest / "render.mp4")
        _check_clock(combined, times)
        if abs(combined["duration_ms"] - info["duration_ms"]) > 3:
            raise CloudError("合并后视频结束时间与原片不符，已停止自动拆镜")
    return clip_clean.package(original, work, dest, source.id, source.original_name,
                              revision.version, cuts, progress, engine=ENGINE,
                              protected=plan.intervals if plan else [])


def process(source, revision, request, progress, checkpoint):
    if not settings.CLIP_CLEAN or not request or not request.get("token"):
        raise CloudError("未启用火山去字幕或缺少上传确认")
    started = time.monotonic()
    resumed = bool(request.get("task_id"))
    with database.SessionLocal() as db:
        key = _key(db, "mediakit")
    work = media_path(source.work_key)
    info = _load_index(work)
    bounds = [0, *revision.cuts, info["frame_count"]]
    shot = request["shot"]
    protected = request.get("protected", [])
    if protected and shot is not None:
        raise CloudError("单镜去字幕范围错误")
    plan = _protected_plan(info, revision.cuts, protected) if protected else None
    first, end = (0, bounds[-1]) if shot is None else bounds[shot-1:shot+1]
    root = f"Clean/{source.id}/v{revision.version}/{uuid4().hex}"
    target = media_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        if not request.get("task_id"):
            progress(15)
            muted = folder / "input.mp4"
            if plan:
                _ordinary_upload(media_path(source.storage_key), info, plan, muted)
            else:
                _encode(media_path(source.storage_key), {**info, "has_audio": False}, first, end, muted)
            progress(25)
            task = _submit(key, muted, request["token"])
            request = {**request, "task_id": task}
            checkpoint(request)
        progress(45)
        received = folder / "output.mp4"
        try:
            timing = _receive(key, request["task_id"], received)
        except RemoteFailure:
            checkpoint({"shot": shot, "token": uuid4().hex, "protected": protected})
            raise
        progress(78)
        dest = folder / "publish"
        result = _package(source, revision, work, info, first, end, shot, received, dest, progress, plan)
        dest.replace(target)
        # An interrupted local run cannot be timed reliably from a later retry.
        if not resumed:
            timing["total_s"] = round(time.monotonic() - started, 3)
        # Keep the server-side checkpoint so a lost file can be downloaded again.
        return {**result, "root": root, "shot": shot, "timing": timing,
                "token": request["token"], "task_id": request["task_id"], "protected": protected}
