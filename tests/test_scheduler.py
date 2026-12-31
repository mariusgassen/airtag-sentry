import contextlib
import datetime as dt
import threading
import types
from unittest.mock import MagicMock

from airtag_sentry import scheduler


def test_schedule_next_uses_db_interval_and_updates_fallback(monkeypatch):
    monkeypatch.setattr(scheduler, "_last_interval_minutes", 15)

    @contextlib.contextmanager
    def fake_get_conn(_url):
        yield object()

    monkeypatch.setattr(scheduler, "get_conn", fake_get_conn)
    monkeypatch.setattr(
        scheduler,
        "get_settings",
        lambda _conn: types.SimpleNamespace(polling_interval_minutes=7),
    )

    fake_sched = MagicMock()
    cfg = types.SimpleNamespace(database_url="postgresql://unused")

    before = dt.datetime.now(dt.timezone.utc)
    scheduler._schedule_next(fake_sched, cfg)
    after = dt.datetime.now(dt.timezone.utc)

    fake_sched.add_job.assert_called_once()
    kwargs = fake_sched.add_job.call_args.kwargs
    assert kwargs["id"] == "poll_once"
    assert kwargs["replace_existing"] is True
    assert before + dt.timedelta(minutes=7) <= kwargs["run_date"] <= after + dt.timedelta(minutes=7)
    assert scheduler._last_interval_minutes == 7


def test_schedule_next_falls_back_when_db_unavailable(monkeypatch):
    monkeypatch.setattr(scheduler, "_last_interval_minutes", 12)

    def broken_get_conn(_url):
        raise RuntimeError("db down")

    monkeypatch.setattr(scheduler, "get_conn", broken_get_conn)

    fake_sched = MagicMock()
    cfg = types.SimpleNamespace(database_url="postgresql://unused")

    before = dt.datetime.now(dt.timezone.utc)
    scheduler._schedule_next(fake_sched, cfg)
    after = dt.datetime.now(dt.timezone.utc)

    fake_sched.add_job.assert_called_once()
    run_date = fake_sched.add_job.call_args.kwargs["run_date"]
    assert before + dt.timedelta(minutes=12) <= run_date <= after + dt.timedelta(minutes=12)


def test_run_poll_schedules_next_even_when_poll_raises(monkeypatch):
    monkeypatch.setattr(scheduler, "poll_once", lambda _cfg: (_ for _ in ()).throw(RuntimeError("boom")))
    scheduled = []
    monkeypatch.setattr(scheduler, "_schedule_next", lambda sched, cfg: scheduled.append((sched, cfg)))

    fake_sched = object()
    cfg = object()
    scheduler._run_poll(fake_sched, cfg)

    assert scheduled == [(fake_sched, cfg)]


def test_late_poll_still_runs_instead_of_ending_the_poll_chain(monkeypatch):
    """Regression test: a poll that woke up 3s late was dropped as a misfire, and
    since each poll schedules the next one, automatic polling stopped for days."""
    monkeypatch.setattr(scheduler, "_schedule_next", lambda sched, cfg: None)
    first_ran, late_ran = threading.Event(), threading.Event()
    monkeypatch.setattr(scheduler, "poll_once", lambda _cfg: first_ran.set())

    sched = scheduler.start_scheduler(object())
    try:
        assert first_ran.wait(5)
        late = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=30)
        sched.add_job(late_ran.set, "date", run_date=late)
        assert late_ran.wait(5)
    finally:
        sched.shutdown()
