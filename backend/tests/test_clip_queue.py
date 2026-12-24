"""Exercise the real conditional claim query without decoding any media."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import clip_worker as worker
from app.models import ClipJob, User, utcnow_naive
from app.models.clip_studio import ClipOutput
from test_clip_library import scene


@pytest.fixture()
def queue(scene, db_session, monkeypatch):
    source, revision = scene
    users = list(db_session.scalars(select(User.id).order_by(User.id).limit(3)))
    monkeypatch.setattr(worker, "_turns", worker._RemixTurns())
    disk = SimpleNamespace(free=1000)
    monkeypatch.setattr(worker.shutil, "disk_usage", lambda path: disk)

    def add(actor, batch="1", *, kind="remix", size=10):
        uid = users[actor]
        job = ClipJob(source_id=source.id, revision_id=revision.id, created_by=uid, kind=kind)
        db_session.add(job)
        db_session.flush()
        if kind == "remix":
            db_session.add(ClipOutput(job_id=job.id, source_id=source.id, user_id=uid,
                                      batch=batch, submitted=utcnow_naive(), trial=False,
                                      estimate=size, reservation=f"test-{job.id}", details={}))
        db_session.commit()
        return job.id

    def take(status="ready"):
        job_id, attempt = worker._claim()
        db_session.expire_all()
        job = db_session.get(ClipJob, job_id)
        assert job.status == "processing" and job.attempt == attempt
        job.status = status
        job.lease_until = None
        db_session.commit()
        return job_id

    return SimpleNamespace(add=add, take=take, disk=disk)


def test_turns_are_per_creator_not_per_submission(queue):
    a = [queue.add(0, batch=str(i // 2)) for i in range(5)]
    b = [queue.add(1, batch="b") for _ in range(3)]
    c = [queue.add(2, batch="c") for _ in range(2)]
    assert [queue.take() for _ in range(10)] == [
        a[0], b[0], c[0], a[1], b[1], c[1], a[2], b[2], a[3], a[4]]
    assert worker._claim() is None
    # A completely new queue starts in submission order.
    again, other = queue.add(0), queue.add(1)
    assert [queue.take(), queue.take()] == [again, other]


def test_new_user_arrives_while_worker_is_rendering(queue, db_session, monkeypatch):
    first, next_in_batch = queue.add(0), queue.add(0)
    started, finish = Event(), Event()
    rendered = []

    def render(job_id, attempt):
        rendered.append(job_id)
        if job_id == first:
            started.set()
            assert finish.wait(timeout=10)
        return {}

    monkeypatch.setattr(worker, "_execute", render)
    with ThreadPoolExecutor(max_workers=1) as consumer:
        in_flight = consumer.submit(worker.process_one)
        try:
            assert started.wait(timeout=10)
            newcomer = queue.add(1)
            active = select(ClipJob.id).where(ClipJob.status == "processing")
            assert list(db_session.scalars(active)) == [first]
            db_session.commit()
        finally:
            finish.set()
        assert in_flight.result(timeout=10)
    assert worker.process_one()
    assert worker.process_one()
    assert not worker.process_one()
    assert rendered == [first, newcomer, next_in_batch]
    assert list(db_session.scalars(select(ClipJob.status))) == ["ready"] * 3


def test_arrival_during_batch_failure_retry_and_cancel(queue, db_session):
    a1, a2, a3 = [queue.add(0) for _ in range(3)]
    assert queue.take() == a1
    b1, b2 = queue.add(1), queue.add(1)
    assert queue.take("failed") == b1
    c = queue.add(2)
    db_session.get(ClipJob, b1).status = "queued"
    db_session.get(ClipJob, a3).status = "cancelled"
    db_session.commit()
    # The newcomer must not leapfrog A, who already waited through B's turn.
    assert [queue.take() for _ in range(4)] == [a2, c, b1, b2]
    assert db_session.get(ClipJob, b1).attempt == 2
    assert worker._claim() is None


def test_disk_limits_apply_before_rotation_and_other_work_still_runs(queue, db_session):
    a = queue.add(0)
    big = queue.add(1, size=2000)
    small = queue.add(1, size=1000)
    other = queue.add(0, kind="export")
    last = queue.add(2)
    assert [queue.take() for _ in range(4)] == [a, small, other, last]
    assert worker._claim() is None
    assert db_session.get(ClipJob, big).status == "queued"
    assert db_session.get(ClipOutput, big).reservation == f"test-{big}"
    queue.disk.free = 2000
    assert queue.take() == big


def test_expired_lease_reenters_creators_turn(queue, db_session):
    original = queue.add(0)
    assert worker._claim() == (original, 1)
    assert worker._claim() is None
    job = db_session.get(ClipJob, original)
    job.lease_until = utcnow_naive() - timedelta(seconds=1)
    db_session.commit()
    assert queue.take() == original
    assert job.attempt == 2
    assert worker._claim() is None
