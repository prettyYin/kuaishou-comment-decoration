"""Small synthetic source-clock cases, independent of the optional speech models."""
import numpy as np

from app.services import clip_script as script
from app.services import clip_speech


def cue(start, text, y=.71):
    return dict(start_ms=start, end_ms=start + 500, box=[.15, y, .85, y + .05], text=text, confidence=.99)


def test_truncated_multibyte_cue_retries_only_that_interval_on_original_clock(tmp_path, monkeypatch):
    voice = script.clip_voice
    monkeypatch.setenv("CLIP_WHISPER_ROOT", str(tmp_path))
    for file in ("bin/whisper-cli", "bin/whisper-cli.exe", "models/ggml-base.bin"):
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).touch()
    bad = ("1\r\n00:00:00,000 --> 00:00:02,000\r\n开头\r\n\r\n"
           "2\r\n00:00:02,000 --> 00:00:32,000\r\n" + "态" * 90).encode("utf-8-sig")[:-1]
    bad += "\r\n\r\n3\r\n00:00:32,000 --> 00:00:35,000\r\n下一句\r\n".encode()
    replacement = "1\n00:00:15,400 --> 00:00:30,020\n我们化妆\n".encode()
    def run(cmd, **kwargs):
        dest = voice.Path(cmd[-1]).with_suffix(".srt")
        dest.write_bytes(bad if dest.name == "speech.srt" else replacement)
    calls = []
    monkeypatch.setattr(voice.subprocess, "run", run)
    monkeypatch.setattr(voice, "_tool", lambda *_: "ffmpeg")
    monkeypatch.setattr(voice, "_run", calls.append)
    result = voice._transcript(tmp_path/"speech.wav", original=tmp_path/"preview.mp4")
    assert result == [(0, 2, "开头"), (17.4, 32, "我们化妆"), (32, 35, "下一句")]
    assert len(calls) == 1 and str(tmp_path/"preview.mp4") in calls[0]
    assert calls[0][calls[0].index("-ss")+1] == "2.0"
    replacement = bad
    # A second corrupt output must not start an unbounded retry loop.
    result = voice._transcript(tmp_path/"speech.wav")
    assert len(calls) == 2 and result[-1] == (32, 35, "下一句")
    assert not any("态态" in text or "\ufffd" in text for _, _, text in result)

    # Invalid UTF-8 alone must trigger recovery, even without a repeated phrase.
    bad = ("1\r\n00:00:00,000 --> 00:00:01,000\r\n第一句\r\n\r\n"
           "2\r\n00:00:01,000 --> 00:00:03,000\r\n看状态").encode()[:-1]
    bad += "\r\n\r\n3\r\n00:00:03,000 --> 00:00:04,000\r\n最后一句\r\n".encode()
    replacement = "1\n00:00:00,200 --> 00:00:01,800\n看状态\n".encode("utf-8-sig")
    calls.clear()
    assert voice._transcript(tmp_path / "speech.wav") == [
        (0, 1, "第一句"), (1.2, 2.8, "看状态"), (3, 4, "最后一句")]
    cut, = calls
    assert float(cut[cut.index("-ss") + 1]) == 1
    assert float(cut[cut.index("-t") + 1]) == 2


def test_timed_speech_matched_subtitles_and_silent_copy():
    data = dict(speech=[[0, 2]], lines=[
        [0, 1.2, "不遮黑眼圈很险老"], [1.2, 2, "只有人声"], [2, 3, "只有音乐"], [3, 4, "想" * 30]])
    ocr = [cue(0, "使用前", .21), cue(0, "不遮黑眼圈很显老"), cue(500, "不遮黑眼圈很显老"),
           cue(2500, "看效果"), cue(3000, "看效果")]
    result = script.compose(data, ocr, [0, 500, 1200, 4000], {})
    assert result == [
        dict(start_ms=0, end_ms=1200, text="不遮黑眼圈很显老", origin="matched"),
        dict(start_ms=1200, end_ms=2000, text="只有人声", origin="audio"),
        dict(start_ms=2500, end_ms=3500, text="看效果", origin="screen"),
    ]


def test_no_audio_and_constant_heading():
    title = [cue(t, "常驻角标", .1) for t in range(0, 10000, 500)]
    result = script.compose(dict(speech=[], lines=[]), [*title, cue(8500, "妆效对比")], [0, 10000], {})
    assert [line["text"] for line in result] == ["妆效对比"]


def test_confirmed_shot_overrides_asr_without_changing_other_lines():
    times = [0, 212.6, 1327.5, 2200]
    result = script.compose(dict(speech=[(0, 2.2)], lines=[(0, .2, "甲"), (.2, 1.35, "错误"),
                                                               (1.35, 2.3, "乙")]), [], times,
                            {"1-2": "已确认", "0-999": "越界"})
    assert [line["text"] for line in result] == ["甲", "已确认", "乙"]
    assert (result[1]["start_ms"], result[1]["end_ms"], result[-1]["end_ms"]) == (213, 1328, 2200)


def test_product_corrections_and_missing_ocr(tmp_path, monkeypatch):
    monkeypatch.setattr(script, "screen", lambda _: [cue(0, "回红可以不买")])
    terms = tmp_path / "terms.json"
    terms.write_text('{"回红可以":"口红可以"}', encoding="utf-8")
    result = script.analyze(tmp_path, [0, 500], False, lambda _: None, terms)
    assert not result["separated"] and result["lines"][0]["text"] == "口红可以不买"
    assert result["lines"][0]["is_speech"] is False
    monkeypatch.setattr(script, "screen", lambda _: None)
    monkeypatch.setattr(script, "audio", lambda *_: dict(separated=False, speech=[(0, 1)], lines=[(0, 1, "原声")]))
    monkeypatch.setattr(clip_speech, "_interpreter", lambda _: (_ for _ in ()).throw(ImportError("unavailable")))
    result = script.analyze(tmp_path, [0, 1000], True, lambda _: None)
    assert not result["ocr"] and result["lines"][0]["text"] == "原声"


def test_recheck_stretched_speech_on_source_clock(tmp_path, monkeypatch):
    raw = dict(separated=True, speech=[(1, 12)], lines=[(1, 2, "开头"), (2, 12, "我们看一下")])
    calls = []
    monkeypatch.setattr(script, "_ffmpeg", lambda track, *args: calls.append(track.name))
    monkeypatch.setattr(script.clip_voice, "_transcript", lambda _: [(0, 2, "我们看一下"), (2, 10.2, "另一边的遮瑕效果")])
    result = script._recover_stretched(tmp_path, raw)
    assert calls == ["vocals.m4a"]
    assert result["lines"] == [(1, 2, "开头"), (2, 4, "我们看一下"), (4, 12, "另一边的遮瑕效果")]
    monkeypatch.setattr(script.clip_voice, "_transcript", lambda _: [(0, 4, "背景音乐"), (4, 10, "重复其他人的话")])
    assert script._recover_stretched(tmp_path, raw) == raw
    raw["speech"] = [(1, 2)]
    assert script._recover_stretched(tmp_path, raw) == raw
    assert len(calls) == 2


def test_speech_music_and_confirmed_intro_are_independent_of_screen_copy():
    lines = [dict(start_ms=i * 480, end_ms=(i + 1) * 480, text=text, origin=origin)
             for i, (text, origin) in enumerate([
                 ("无字幕讲解", "audio"), ("歌曲", "audio"), ("有字幕的歌词", "matched"),
                 ("配乐下的讲解", "matched"), ("引导语", "confirmed"), ("一镜到底文案", "screen"),
             ])]
    lines[1]["edit"] = "保留修改"
    mix = np.array([[.92, .01, .1], [.01, .35, .96], [.02, .72, .95], [.06, .03, .92],
                    [.01, .73, .97], [.92, .01, .01]])
    vocals = mix.copy()
    vocals[3] = [.94, .01, .08]
    result = clip_speech.classify(lines, mix, vocals, lambda _: {})
    assert [l["is_speech"] for l in result] == [True, False, False, True, True, False]
    assert [{k: v for k, v in row.items() if k != "is_speech"} for row in result] == lines
    assert "is_speech" not in lines[0]


def test_uncertain_singing_needs_independent_narration_evidence():
    scores = np.array([[.9, .0, .12], [.52, .18, .7], [.51, .22, .63]])
    lines = [dict(start_ms=i * 480, end_ms=(i + 1) * 480, text="讲解或背景采样", origin="audio")
             for i in range(3)]
    hidden = clip_speech.classify(lines, scores, scores, lambda _: {})
    assert [l["is_speech"] for l in hidden] == [True, False, False]
    checked = clip_speech.classify(lines, scores, scores, lambda points: {p: .8 for p in points})
    assert [l["is_speech"] for l in checked] == [True, True, False]


def test_classification_uses_source_time_and_partial_windows():
    scores = np.array([[1., 0., 0.], [0., 1., 0.]])
    assert np.allclose(clip_speech._mean(scores, 360, 840), [.25, .75, 0])
    assert np.allclose(clip_speech._mean(scores, 480, 481), [0, 1, 0])


def test_opening_and_product_evidence_ignore_creative_edits():
    lines = [dict(start_ms=0, end_ms=480, text="开场", origin="audio"),
             dict(start_ms=480, end_ms=960, text="未知内容", origin="audio", edit="遮瑕")]
    mix = np.array([[.24, .01, .65], [.13, .03, .85]])
    vocals = np.array([[.65, .01, .03], [.40, .01, .06]])
    def compare(points):
        return {p: .58 for p in points}

    result = clip_speech.classify(lines, mix, vocals, compare)
    assert [l["is_speech"] for l in result] == [True, False]
    lines[1].update(text="展示遮瑕效果", edit="未知内容")
    assert clip_speech.classify(lines, mix, vocals, compare)[1]["is_speech"]
