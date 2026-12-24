from app.schemas.clip_lab import ClipPortraitUnit
from app.services.clip_portraits import choices


def unit(shot, origin, family, *, source=1, ms=1600, subtype="状态展示", possible=()):
    return ClipPortraitUnit(
        brand_id=3, spu_id=1, source_id=source, version=2, name="室内_微笑",
        first_shot=shot, last_shot=shot, start_frame=shot * 50, end_frame=shot * 50 + 40,
        duration_ms=ms, subtype=subtype, family_key=family, origin_key=origin, origin_candidates=possible,
    )


def test_one_best_edit_per_other_origin_preserving_every_occurrence():
    target = unit(5, "A", "selfie", source=3)
    longer = unit(22, "A", "selfie", ms=2870)
    street = unit(27, "D", "street", source=3, ms=2500)
    before_after = unit(12, "B", "change", source=2, subtype="妆前妆后")
    smile = unit(1, "C", "smile", ms=1430)
    other = unit(18, "C", "smile", source=2, ms=2630)
    pool = [target, before_after, other, longer, smile, street]
    result = choices(target, pool)
    assert result == choices(target, reversed(pool))
    assert [o.preferred for o in result.alternatives] == [smile, street, before_after]
    assert result.alternatives[0].other_edits == [other]
    assert result.same_origin == [longer]
    assert not result.visual_candidates and not result.withheld
    assert choices(longer, pool).alternatives[0].preferred == other
    assert not choices(target, [target, longer]).alternatives
    # 12.18.7 shots 05 and 27 are separate originals in the same category.
    assert choices(street, [target, street]).alternatives[0].preferred == target
    kept = choices(target, pool, used=[street])
    assert kept.same_origin == [longer]
    assert [(i.unit, i.reason) for i in kept.withheld] == [(street, "already_used")]


def test_ambiguous_visual_matches_do_not_confirm_or_silently_reuse_an_original():
    target = unit(12, "B", "change")
    suspected = unit(9, None, "change", possible=["B"])
    different_scene = unit(26, None, "profile", possible=["B", "C"])
    lookalike = unit(4, "D", "change")
    unknown = unit(5, None, "car")
    result = choices(target, [target, suspected, different_scene, lookalike, unknown])
    assert not result.alternatives and not result.same_origin
    assert [o.preferred for o in result.visual_candidates] == [unknown]
    assert sorted((i.unit.first_shot, i.reason) for i in result.withheld) == [
        (4, "similar"), (9, "similar"), (26, "similar"),
    ]
    result = choices(suspected, [target, different_scene, unknown])
    assert not result.alternatives and not result.same_origin
    assert [o.preferred for o in result.visual_candidates] == [unknown]
    assert not suspected.origin_key and suspected.origin_candidates == ["B"]


def test_exclude_occupied_origins_visual_duplicates_other_products_and_overlapping_edits():
    target = unit(5, "A", "selfie")
    b = unit(6, "B", "change")
    c = unit(9, "C", "car")
    d = unit(10, "D", "smile")
    e = unit(11, "E", "smile")
    pool = [target, b, c, d, e, d.model_copy(update={"spu_id": 2}),
            b.model_copy(update={"brand_id": 1}), unit(5, "Z", "overlap")]
    occupied = [unit(1, None, "profile", possible=["B"]), unit(2, "C", "another-scene"),
                d.model_copy(update={"spu_id": 2})]
    result = choices(target, pool, used=occupied)
    assert [o.preferred for o in result.alternatives] == [d]
    assert [(i.unit, i.reason) for i in result.withheld] == [
        (b, "already_used"), (c, "already_used"), (e, "similar"),
    ]
    assert not choices(target, pool, used=[*occupied, d]).alternatives
