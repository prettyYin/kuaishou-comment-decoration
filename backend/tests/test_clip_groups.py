"""Synthetic cues only. Raw speaker embeddings and business videos stay local."""
import numpy as np
import pytest

from app.services.clip_groups import _confirmed_lines, group_shots, reused
from app.services.clip_voice import RATE, _music_similarity


@pytest.mark.parametrize("shots,expected", [
    (62, [(11, 28), (29, 61)]),
    (77, [(15, 30)]),
    (63, [(16, 29)]),
])
def test_continuous_voice_across_inserts_and_adjacent_endorsements(shots, expected):
    bounds = [i * 60 for i in range(shots + 1)]
    times = [i * 2 for i in range(shots + 1)]
    scenes = np.random.default_rng(123).normal(size=(shots, 16, 16))
    primary = {t: 0.79 for t in times[1:-1]}
    secondary = {}
    transcript = [(0, 1, "口红可以不买，遮瑕液你要买")]
    for first, last in expected:
        start, end = times[first - 1], times[last]
        for boundary in (start, end):
            primary[boundary], secondary[boundary] = 0.41, 0.39
        transcript.append((start, start + 1, "大家好，我跟大家分享遮瑕液" if first != 16 else "早上用这个遮瑕液"))
        scenes[last - 1] = scenes[first - 1]
    last_time = times[expected[-1][1]]
    transcript.append((last_time, last_time + 1, "我用的遮瑕液"))  # music transcription artefact
    results = group_shots(bounds, times, [(0, last_time)], primary, secondary, transcript, scenes)
    assert [(bounds.index(g["start_frame"]) + 1, bounds.index(g["end_frame"])) for g in results] == expected
    for g in results:
        assert g["inner_score"] == 0.79 and "回到相似场景" in g["cues"]
        assert "person" not in g and "category" not in g


def test_no_product_or_insufficient_voice_or_unconfirmed_transition():
    bounds = [0, 300, 600, 900]
    times = [0, 10, 20, 30]
    scenes = np.zeros((3, 16, 16))
    primary = {10: 0.33, 20: 0.48}
    secondary = {10: 0.32, 20: 0.82}

    def run(speech, text):
        return group_shots(bounds, times, speech, primary, secondary, [(10, 12, text)], scenes)

    assert not run([], "大家好，我用的遮瑕液")
    assert not run([(0, 30)], "大家好，我跟大家分享一首歌")
    assert not run([(0, 30)], "有黑眼圈")
    assert not run([(11, 12)], "大家好，我用的遮瑕液")
    group, = run([(0, 30)], "我用的遮瑕液")
    assert group["start_frame"] == 300 and group["end_frame"] == 900
    assert group["end_score"] is None


def test_pitch_without_personal_language_uses_spatial_evidence_for_return():
    times = [0, 3, 6, 9, 12, 15]
    scenes = np.random.default_rng(123).normal(size=(5, 16, 16))
    scenes[-1] = scenes[1]
    def detect(verified):
        return group_shots([t*30 for t in times], times, [(3, 15)], {3: .2}, {3: .2},
                           [(3, 5, "遮瑕用这个")], scenes,
                           verify_return=lambda pairs: verified and pairs == [(1, 3), (1, 4)])
    assert not detect(False)
    scenes[-1] = -scenes[1]
    group, = detect(True)
    assert (group["start_frame"], group["end_frame"]) == (90, 450)
    scenes[2:] = scenes[1]
    assert not detect(True)  # A static sales pitch never left the opening scene.


def test_preserve_short_sting_but_avoid_clipping_sentence():
    times = [0, 10, 12.6, 22, 24.2, 36]
    scenes = np.zeros((5, 16, 16))
    changes = {10: 0.3, 12.6: 0.2, 22: 0.48, 24.2: 0.36}
    groups = group_shots(
        [0, 300, 378, 660, 726, 1080], times, [(0, 24)], changes, changes,
        [(1, 3, "我用的遮瑕液"), (10, 12.5, "过场"), (13, 15, "我用的遮瑕液"),
         (21, 22.8, "真的可以试一试")], scenes,
    )
    assert [(g["start_frame"], g["end_frame"]) for g in groups] == [(0, 300), (378, 726)]


def test_reuse_needs_visual_similarity_and_rhythm():
    a = dict(signature="a5" * 32, lengths=[10, 20, 30, 40], duration_ms=10000)
    assert reused(a, {**a, "signature": "a4" + "a5" * 31})
    assert not reused(a, {**a, "signature": "5a" * 32})
    assert not reused(a, {**a, "lengths": [10, 21, 29, 40]})
    assert not reused(a, {**a, "duration_ms": 12200})


def test_music_requires_common_tonal_content_on_both_sides():
    t = np.arange(RATE * 4) / RATE
    music = np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 330 * t)
    changed = np.where(t < 2, music, np.sin(2 * np.pi * 710 * t))
    assert _music_similarity(music, 2) > .95
    assert _music_similarity(changed, 2) < .35
    assert _music_similarity(np.where(t < 2, music, 0), 2) == 0
    assert _music_similarity(music, .3) == 0


def test_repeated_intro_and_unspoken_outro_need_visual_and_music_evidence():
    times = [0, 11, 14, 18, 22, 26, 30, 32, 34, 36, 47]
    bounds = [t * 30 for t in times]
    changes = {11: .39, 14: .12, 30: .31, 36: .41}
    scenes = np.random.default_rng(24).normal(size=(10, 16, 16))
    scenes[1] = scenes[5]
    scenes[6:9] = scenes[4:1:-1]
    script = [(1, 3, "我用的遮瑕液"), (11, 13, "左右对比"), (14, 16, "大家好，分享遮瑕液"),
              (27, 29, "试试吧")]
    music = {14: .52, 30: .48, 32: .43, 34: .61}

    def run(scores, verify=lambda pairs: True, lines=script):
        return group_shots(bounds, times, [(0, 30)], changes, changes, lines, scenes, scores,
                           verify_views=verify)

    first, second = run(music)
    assert first["end_frame"] == second["start_frame"] == bounds[1]
    assert second["end_frame"] == bounds[9]
    assert second["opening"] == "左右对比" and second["closing"] == "试试吧"
    assert second["duration_ms"] == 25000 and second["speech_ratio"] == .76
    assert second["start_score"] == .39 and second["end_score"] == .41
    assert second["lengths"] == [90, 120, 120, 120, 120, 60, 60, 60]
    assert len(second["signature"]) == 8 * 16
    assert run({})[1]["start_frame"] == bounds[2]
    assert run({**music, 32: .1})[1]["end_frame"] == bounds[6]
    assert run(music, lines=script + [(31, 32, "下一段口播")])[1]["end_frame"] == bounds[6]
    unverified = run(music, verify=lambda pairs: False)[1]
    assert (unverified["start_frame"], unverified["end_frame"]) == (bounds[2], bounds[6])
    scenes[7] = np.zeros((16, 16))
    assert run(music)[1]["end_frame"] == bounds[6]


def test_corrected_text_never_shifts_to_an_adjacent_shot(tmp_path):
    (tmp_path / "confirmed-lines.json").write_text('{"90-120":"校对台词"}', encoding="utf-8")
    original = dict(start_frame=90, end_frame=240, opening="转写原文", closing="末句")
    group = original.copy()
    _confirmed_lines(tmp_path, [0, 90, 120, 240], [group])
    assert group["opening"] == "校对台词" and group["opening_asr"] == original["opening"]
    group = original.copy()
    _confirmed_lines(tmp_path, [0, 90, 121, 240], [group])
    assert group == original
