"""Synthetic cues only. Raw speaker embeddings and business videos stay local."""
import numpy as np
import pytest

from app.services.clip_groups import group_shots, reused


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
