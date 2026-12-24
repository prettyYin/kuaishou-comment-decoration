"""Offline section learning, whole-asset indexing and type-safe replacement."""
import pytest
from sqlalchemy import select

from app import clip_worker
from app.models import ClipRevision
from app.services import clip_library_jobs as jobs, clip_originals, clip_sections
from test_clip_remix import API, ffmpeg, pair, scene


def sample(kind, bounds, **kwargs):
    example = clip_sections.Section(source_id=1, version=1, first_shot=1,
                                    last_shot=len(bounds)-1, kind=kind, **kwargs)
    return example.compile("original", bounds, lambda n: str(n)*128)


def test_matching_uses_the_entire_interval_and_rejects_ambiguous_transfers():
    example = sample("interview", [0, 50, 80, 100])
    keys = {1: "b"*128, 2: "1"*128, 3: "2"*128, 4: "3"*128}
    bounds = [0, 28, 69, 99, 123]
    hit, = clip_sections.match([example], "another", bounds, keys)
    assert (hit["kind"], hit["first_shot"], hit["last_shot"]) == ("interview", 2, 4)
    assert not clip_sections.match([example], "another", bounds, {**keys, 3: "f"*128})
    assert not clip_sections.match([example], "another", bounds, {**keys, 3: keys[4], 4: keys[3]})
    assert not clip_sections.match([example], "original", [0, 50, 81, 100], keys)
    assert not clip_sections.match([example, dict(example, kind="promo")], "another", bounds, keys)


def test_complete_take_needs_its_own_matching_picture_and_length():
    row = sample("one_take", [0, 462])
    assert clip_sections.match([row], "new", [0, 440], {1: "1"*128})
    assert not clip_sections.match([row], "new", [0, 462], {1: "f"*128})
    assert not clip_sections.match([row], "new", [0, 90], {1: "1"*128})


def test_promotion_retains_flashes_and_tolerates_their_removal():
    row = sample("promo", [0, 70, 72, 74, 120])
    keys = {1: "1"*128, 4: "4"*128}
    assert clip_sections.match([row], "another", [0, 70, 72, 74, 120], keys)[0]["last_shot"] == 4
    shorter, = clip_sections.match([row], "another", [0, 70, 116], {1: "1"*128, 2: "4"*128})
    assert shorter["last_shot"] == 2 and shorter["end_frame"] == 116
    # A missing thumbnail for a real shot must never be treated as a transition.
    assert not clip_sections.match([row], "another", [0, 70, 88, 90, 120], keys)


def test_pain_is_private_and_cannot_cross_a_section_boundary():
    row = sample("action", [0, 40, 100], names=["粉扑拍开", "痛点展示"], category="痛点展示", role="pain")
    hits = clip_sections.match([row], "original", [0, 40, 100], {})
    assert not clip_sections.apply([], hits, [0, 40, 100], {40})
    unit, = clip_sections.apply([], hits, [0, 40, 100], {0, 100})
    assert unit["profile"]["role"] == "pain" and unit["name"] == "粉扑拍开_痛点展示"
    assert len(unit["children"]) == 2


@pytest.mark.parametrize("kind,donor_kind", [
    ("interview", "interview"), ("promo", "promo"), ("interview", "promo"),
])
def test_studio_switches_only_matching_sections_at_natural_speed(
        pair, client, super_admin_headers, db_session, monkeypatch, kind, donor_kind):
    donor, source, _ = pair
    def learned(s, revision):
        if s.id == source.id:
            return [dict(kind=kind, first_shot=3, last_shot=4, start_frame=48, end_frame=180)]
        return [dict(kind=donor_kind, first_shot=1, last_shot=2, start_frame=0, end_frame=120)]
    monkeypatch.setattr(clip_originals, "recognized", learned)
    for s in (source, donor):
        s.stream_info = dict(s.stream_info, width=64, height=96)
        rev = db_session.scalar(select(ClipRevision).filter_by(source_id=s.id, version=s.version))
        clip_originals.enqueue(db_session, s, rev)
    db_session.commit()
    assert clip_worker.process_one() and clip_worker.process_one()
    jobs.discover()
    while jobs.process_one():
        pass
    response = client.post(f"{API}/studio/{source.id}/plan", headers=super_admin_headers, json={})
    assert response.is_success, response.text
    tree = response.json()["tree"]
    assert tree[-1]["section"] == kind
    assert tree[-1]["children"] and all("section" not in child for child in tree[-1]["children"])
    assert all("section" not in item for item in tree[:-1])
    last = response.json()["plan"]["positions"][-1]
    assert (last["start_frame"], last["end_frame"]) == (48, 180)
    if kind == donor_kind:
        assert last["replacement"]["whole"] == kind and last["replacement"]["speed"] == 1
        assert last["replacement"]["original"] and last["replacement"]["end_frame"] == 120
    else:
        assert not last["replacement"]
