"""Development only. A single approved silent shot. Remove this adapter before release."""
from fractions import Fraction
from pathlib import Path
from uuid import uuid4


def process(muted: Path, output: Path, state: Path):
    from app.config import settings
    if not (settings.APP_ENV == "development" and settings.CLIP_LAB_DEV and settings.CLIP_CLEAN):
        raise RuntimeError("MediaKit is disabled outside the development lab")
    from app import database
    from app.services import clip_engine, clip_volcengine
    if clip_engine._index(muted)["has_audio"]:
        raise ValueError("Expected silent upload")
    with database.SessionLocal() as db:
        key = clip_volcengine._key(db, "mediakit")
    # Never resubmit a job when a download has failed. Keep the request id across restarts.
    state.mkdir(exist_ok=True, parents=True)
    token = state/"request"
    task = state/"task"
    if not task.exists():
        if token.exists():
            raise ValueError("上次云端提交状态未知，先核对原任务，已阻止再次上传")
        with token.open("x", encoding="ascii") as stream:
            stream.write(uuid4().hex)
        remote = clip_volcengine._submit(key, muted, token.read_text("ascii"))
        with task.open("x", encoding="ascii") as stream:
            stream.write(remote)
    received = state/"received.mp4"
    if not received.exists():
        download = state/(uuid4().hex+".partial.mp4")
        clip_volcengine._receive(key, task.read_text("ascii"), download)
        download.replace(received)
    normalize(muted, received, output)


def normalize(muted, received, output):
    """Some remote MP4s declare a one-tick final sample. Copy only, never invent a frame."""
    from app.services import clip_engine as engine
    from app.services.clip_library_media import clock, verify
    source, result = engine._index(muted), engine._index(received)
    expected, actual = clock(source), clock(result)
    if (len(expected) != len(actual) or result["has_audio"]
            or any(abs(a-b) > 3 for a, b in zip(expected[:-1], actual[:-1]))):
        raise ValueError("云端帧数或帧时间与静音输入不符")
    if abs(expected[-1]-actual[-1]) <= 3:
        received.replace(output)
        return
    if (actual[-1]-actual[-2] > 1 or len(expected) < 3
            or any(abs((b-a)-(expected[1]-expected[0])) > .01 for a, b in zip(expected, expected[1:]))):
        raise ValueError("云端输出末帧时长异常")
    ticks = round((expected[1]-expected[0]) / 1000 / Fraction(*result["time_base"]))
    fixed = output.with_suffix(".corrected.mp4")
    engine._run([engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(received),
                 "-an", "-c:v", "copy", "-bsf:v", f"setts=pts=PTS:dts=DTS:duration={ticks}",
                 "-video_track_timescale", "90000", "-movflags", "+faststart", str(fixed)])
    verify(fixed, expected, False)
    fixed.replace(output)
