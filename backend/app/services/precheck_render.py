"""Apply only confirmed edits. All time and box coordinates refer to the original."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.services import clip_engine as engine
from app.services.clip_captions import stamp, units
from app.services.clip_precheck import inspect_video


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    action: Literal["caption", "mask", "mute", "cut", "voice", "shot"]
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    text: str = Field(default="", max_length=160)
    y: float = Field(default=.75, ge=0, le=1)
    height: float = Field(default=.09, ge=.02, le=.4)
    # A shot borrows only picture from another interval of the same film.
    offset: float = Field(default=0, ge=0)


edits = TypeAdapter(Annotated[list[Edit], Field(min_length=1, max_length=60)])


def validate(plan, info, recordings):
    if sum(e.action == "voice" for e in plan) != len(recordings):
        raise ValueError("请为每个替换口播片段选择一份录音")
    if sum(e.action in ("shot", "voice") for e in plan) > 12:
        raise ValueError("一次最多替换 12 段口播或画面")
    duration = info["duration"]
    for i, e in enumerate(plan):
        if e.end > duration or e.end - e.start < .14999:
            raise ValueError("请在片长内选择至少 0.15 秒的修复区间")
        if e.action == "caption" and not e.text.strip():
            raise ValueError("请输入新字幕或改为只遮挡")
        if e.action in ("mute", "voice") and not info["audio"]:
            raise ValueError("这条视频没有音轨")
        if e.action == "shot" and (e.offset + e.end - e.start > duration + .001 or
                                   e.offset < e.end and e.offset + e.end - e.start > e.start):
            raise ValueError("借用画面需在片长内且不能与替换区间重叠")
        def track(item):
            return "audio" if item.action in ("mute", "voice") else "picture"
        for prior in plan[:i]:
            if prior.start < e.end and e.start < prior.end and (
                    "cut" in (e.action, prior.action) or track(prior) == track(e)):
                raise ValueError("修复时间重叠，请调整或撤销同一轨道的操作")
    if duration - sum(e.end-e.start for e in plan if e.action == "cut") < .15:
        raise ValueError("请至少保留 0.15 秒画面")


def subtitle(e, w, h, y, height):
    # No raw user text in the FFmpeg filter graph or ASS overrides.
    text = re.sub(r"\s+", " ", e.text.strip()).translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))
    size = round(min(.067*w, height*.76, w*.91/max(1, units(text))))
    if size < .024*w:
        raise ValueError("字幕过长或遮挡区域过窄，请精简文字或加高遮挡区域")
    tags = rf"{{\pos({w//2},{y+height//2})\fs{size}\bord{max(1, round(.062*size))}}}"
    return f"Dialogue: 0,{stamp(e.start*1000)},{stamp(e.end*1000)},Caption,,0,0,0,,{tags}{text}"


def render(source: Path, folder: Path, plan: list[Edit], recordings: list[Path]):
    info = inspect_video(source)
    validate(plan, info, recordings)
    w, h = (info[k] + info[k] % 2 for k in ("width", "height"))
    duration = info["duration"]
    inputs = [*engine._INPUT_OPTIONS, "-i", str(source)]
    graph = [f"[0:v:0]setpts=PTS-STARTPTS,pad={w}:{h},setsar=1,format=yuv420p[v0]"]
    subtitles = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "ScaledBorderAndShadow: yes", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Caption,Microsoft YaHei,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,2,0,5,0,0,0,1", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    v, audio = "[v0]", "[a0]"
    if info["audio"]:
        graph.append("[0:a:0]aresample=48000:async=1:first_pts=0,apad,atrim=duration=" + str(duration) + audio)
    cuts, takes = [], iter(recordings)
    stream = 0
    for i, e in enumerate(plan, 1):
        start, end = f"{e.start:.4f}", f"{e.end:.4f}"
        length = e.end - e.start
        when = f"gte(t,{start})*lt(t,{end})"
        if e.action == "cut":
            cuts.append((when, length, end))
        elif e.action in ("caption", "mask"):
            height = min(h, max(8, round(h*e.height/2)*2))
            y = min(h-height, max(0, round((h*e.y-height/2)/2)*2))
            radius = max(1, min(w//4, height//4, round(w*.022)))
            graph += [
                f"{v}split[base{i}][band{i}]",
                f"[band{i}]crop={w}:{height}:0:{y},boxblur={radius}:3[blur{i}]",
                f"[base{i}][blur{i}]overlay=0:{y}:enable='{when}'[v{i}]",
            ]
            v = f"[v{i}]"
            if e.action == "caption":
                subtitles.append(subtitle(e, w, h, y, height))
        elif e.action == "shot":
            stream += 1
            inputs += [*engine._INPUT_OPTIONS, "-ss", f"{e.offset:.4f}", "-t", f"{length:.4f}", "-i", str(source)]
            graph += [
                f"[{stream}:v:0]setpts=PTS-STARTPTS+{start}/TB,pad={w}:{h},setsar=1[shot{i}]",
                f"{v}[shot{i}]overlay=enable='{when}'[v{i}]",
            ]
            v = f"[v{i}]"
        else:
            graph.append(f"{audio}volume=0:enable='{when}'[silent{i}]")
            audio = f"[silent{i}]"
            if e.action == "voice":
                stream += 1
                recording = next(takes)
                inputs += ["-protocol_whitelist", "file", "-format_whitelist", "wav,mp3", "-i", str(recording)]
                graph += [
                    f"[{stream}:a:0]aresample=48000,atrim=duration={length:.4f},asetpts=PTS-STARTPTS,"
                    f"adelay={round(e.start*1000)}:all=1[dub{i}]",
                    f"{audio}[dub{i}]amix=inputs=2:duration=first:normalize=0[a{i}]",
                ]
                audio = f"[a{i}]"
    if any(s.startswith("Dialogue:") for s in subtitles):
        (folder / "new.ass").write_text("\n".join(subtitles)+"\n", encoding="utf-8")
        graph.append(f"{v}ass=new.ass[painted]")
        v = "[painted]"
    if cuts:
        select = "not(" + "+".join(x[0] for x in cuts) + ")"
        shift = "".join(f"-{length:.4f}*gte(T,{end})/TB" for _, length, end in cuts)
        graph.append(f"{v}select='{select}',setpts='PTS{shift}'[kept]")
        v = "[kept]"
        if info["audio"]:
            graph.append(f"{audio}aselect='{select}',asetpts=N/SR/TB[sound]")
            audio = "[sound]"
    (folder / "edits.txt").write_text(";\n".join(graph), encoding="utf-8")
    output = folder / "repaired.mp4"
    engine._run([engine._tool("ffmpeg"), "-v", "error", "-nostdin", *inputs, "-filter_complex_threads", "2",
                 "-/filter_complex", "edits.txt", "-map", v, *(["-map", audio, "-c:a", "aac"] if info["audio"] else []),
                 "-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                 "-movflags", "+faststart", "-fps_mode", "vfr", "-map_metadata", "-1", str(output)],
                cwd=folder, timeout=1800)
    if abs(inspect_video(output)["duration"] - duration + sum(c[1] for c in cuts)) > .2:
        raise ValueError("修复后的时长异常，请核对区间")
    return output
