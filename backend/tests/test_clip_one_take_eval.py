"""Read-only one-take candidate ranking, independent of customer footage."""
from dataclasses import replace

import pytest

from scripts.clip_one_take_eval import Shot, evaluate, speech_fraction


def test_speech_uses_intersection_without_double_counting_text_or_music():
    lines = [
        dict(origin="matched", is_speech=True, start_ms=900, end_ms=1200),
        dict(origin="audio", is_speech=True, start_ms=600, end_ms=950),
        dict(origin="audio", is_speech=False, start_ms=500, end_ms=600),
        dict(origin="screen", is_speech=True, start_ms=500, end_ms=1000),
    ]
    assert speech_fraction(lines, 500, 1000) == pytest.approx(0.8)
    with pytest.raises(ValueError):
        speech_fraction([dict(origin="audio", start_ms=0, end_ms=500)], 0, 500)


def test_held_source_cannot_train_on_its_own_labels_and_can_abstain():
    sources = {1: [Shot(1, 1, 13, 0, True)], 2: [Shot(2, 4, 15, 0, True)],
               3: [Shot(3, 8, 20, 0, True), Shot(3, 9, 4, 1, False)]}
    result = evaluate(sources, 3)
    assert result["references"] == 2 and result["nearest"] == 8
    assert result["candidates"] == []
    sources[3] = [replace(s, confirmed=not s.confirmed) for s in sources[3]]
    assert evaluate(sources, 3) == {**result, "confirmed": [9]}


def test_new_source_does_not_need_a_label_or_a_take_at_the_end():
    sources = {1: [Shot(1, 1, 13, 0, True)], 2: [Shot(2, 4, 15, 0, True)],
               3: [Shot(3, 1, 14, 0, False), Shot(3, 2, 13, 0, False, kol=True),
                   Shot(3, 3, 20, 1, False)]}
    result = evaluate(sources, 3)
    assert result["longest"] == 3
    assert result["eligible"] == 2 and result["candidates"] == [1]
    assert not result["confirmed"]
    sources[3] = [sources[3][1]]
    result = evaluate(sources, 3)
    assert result["nearest"] is None and result["candidates"] == []


def test_two_positives_from_one_source_are_not_two_independent_films():
    sources = {1: [Shot(1, 1, 13, 0, True), Shot(1, 2, 15, 0, True)],
               2: [Shot(2, 3, 13, 0, True)]}
    with pytest.raises(ValueError):
        evaluate(sources, 2)
