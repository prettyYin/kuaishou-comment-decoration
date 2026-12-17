from __future__ import annotations

import httpx
import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session

import app.services.packaging as packaging_svc
from app.config import settings
from app.jobs import register_jobs
from app.models.packaging import Material, PackagingOrder


def test_zero_baseline_like_order_progress_and_completion(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    mat = Material(
        photo_id="5216013010056458347",
        photo_name="0赞新视频测试素材",
        short_url="https://v.kuaishou.com/mock0",
        rename_status="success",
    )
    db_session.add(mat)
    db_session.flush()

    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="like",
        comment_count=0,
        selected_comment_ids=[],
        comments_snapshot=[],
        customer_sn="pkg_zero_baseline_test_1",
        order_start_num=0,
        order_end_num=0,
        order_num=60,
        status="processing",
    )
    db_session.add(order)
    db_session.commit()
    db_session.refresh(order)

    monkeypatch.setattr(
        packaging_svc,
        "fetch_video_like_count_from_short_url",
        lambda *_args, **_kwargs: 25,
    )
    res_mid = packaging_svc.sync_yunyeka_orders(db_session, force=True)
    db_session.refresh(order)
    assert res_mid["completed"] == 0
    assert order.order_start_num == 0
    assert order.order_end_num == 25
    assert order.status == "processing"

    monkeypatch.setattr(
        packaging_svc,
        "fetch_video_like_count_from_short_url",
        lambda *_args, **_kwargs: 60,
    )
    res_done = packaging_svc.sync_yunyeka_orders(db_session, force=True)
    db_session.refresh(order)
    assert res_done["completed"] == 1
    assert order.order_start_num == 0
    assert order.order_end_num == 60
    assert order.status == "completed"
    assert order.completed_at is not None


def test_fetch_like_count_returns_zero_without_retry_and_retries_transient_failure() -> None:
    zero_calls = 0

    def _zero_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal zero_calls
        zero_calls += 1
        return httpx.Response(200, text='<html>{"likeCount": 0}</html>')

    with httpx.Client(transport=httpx.MockTransport(_zero_handler)) as client:
        val = packaging_svc.fetch_video_like_count_from_short_url(
            "https://v.kuaishou.com/zero", http_client=client
        )
    assert val == 0
    assert zero_calls == 1

    retry_calls = 0

    def _retry_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal retry_calls
        retry_calls += 1
        if retry_calls == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text='<html>{"likeCount": 42}</html>')

    with httpx.Client(transport=httpx.MockTransport(_retry_handler)) as client:
        val2 = packaging_svc.fetch_video_like_count_from_short_url(
            "https://v.kuaishou.com/retry", http_client=client
        )
    assert val2 == 42
    assert retry_calls == 2


def test_scheduler_disabled_jobs_skips_only_configured_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings,
        "SCHEDULER_DISABLED_JOBS",
        "kuaishou_token_refresh_job,account_session_keepalive_job",
    )
    sched = BackgroundScheduler(timezone="UTC")
    register_jobs(sched)
    job_ids = {job.id for job in sched.get_jobs()}
    assert job_ids == {
        "live_monitor_job",
        "yunyeka_order_poll_job",
        "auto_packaging_tick_job",
        "auto_packaging_queue_job",
        "comment_reply_poll_job",
    }
