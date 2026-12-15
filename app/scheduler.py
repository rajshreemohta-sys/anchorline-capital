"""APScheduler wiring. Timezone America/New_York, except the report, which is 19:00 Asia/Kolkata."""
from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import config, db, jobs, timeutil

_sched: BackgroundScheduler | None = None


def _wrap(name, fn):
    def run():
        jobs.safe(name, fn)
    run.__name__ = f"job_{name}"
    return run


def start() -> BackgroundScheduler:
    global _sched
    if _sched is not None:
        return _sched
    s = BackgroundScheduler(timezone=timeutil.NY, job_defaults={"coalesce": True, "max_instances": 1,
                                                                "misfire_grace_time": 600})
    s.add_job(_wrap("tick", lambda: jobs.tick("apscheduler")), IntervalTrigger(seconds=config.TICK_SECONDS), id="tick")
    s.add_job(_wrap("ingest", jobs.job_ingest), IntervalTrigger(seconds=config.INGEST_SECONDS), id="ingest")
    s.add_job(_wrap("inbox", jobs.job_inbox), IntervalTrigger(seconds=config.INBOX_SECONDS), id="inbox")
    s.add_job(_wrap("open_check", jobs.job_open_check),
              CronTrigger(day_of_week="mon-fri", hour=9, minute=30, second=20, timezone=timeutil.NY), id="open_check")
    s.add_job(_wrap("report", jobs.job_report),
              CronTrigger(hour=config.REPORT_HOUR_IST, minute=0, timezone=timeutil.IST), id="report")
    s.add_job(_wrap("link_recheck", jobs.job_link_recheck),
              CronTrigger(hour=3, minute=30, timezone=timeutil.IST), id="link_recheck")
    s.start()
    _sched = s
    db.log_event("startup", "scheduler started: tick 5m, ingest 15m (24/7), inbox 5m, report 19:00 IST, "
                            "open check 09:30 ET, link re-check nightly")
    return s


def stop() -> None:
    global _sched
    if _sched:
        _sched.shutdown(wait=False)
        _sched = None
