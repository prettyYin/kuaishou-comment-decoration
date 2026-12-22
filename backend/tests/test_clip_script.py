"""Small synthetic source-clock cases, independent of the optional speech models."""
from app.services import clip_script as script


def cue(start, text, y=.71):
    return dict(start_ms=start, end_ms=start + 500, box=[.15, y, .85, y + .05], text=text, confidence=.99)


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
    monkeypatch.setattr(script, "screen", lambda _: None)
    monkeypatch.setattr(script, "audio", lambda *_: dict(separated=False, speech=[(0, 1)], lines=[(0, 1, "原声")]))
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
