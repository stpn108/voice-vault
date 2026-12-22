"""
voice-vault entrypoint: migrate the schema, then run the import/delete cycle
on a schedule (REQ-001) and, with an API key, the analysis of new recordings (REQ-007),
the lexicon run (REQ-016) and the documentation run (REQ-017).
"""
import os
import logging
from typing import Optional

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import redaction
from analysis_job import AnalysisJob, build_analysis_job, build_documentation_job, build_knowledge_job
from config import load_config
from database import engine, migrate_schema
from plaud_client import build_client
from recording_service import claim_sync_request
from sync_job import SyncJob
from utils import LOCAL_TZ, now_utc, setup_logging

setup_logging()
log = logging.getLogger(__name__)
# APScheduler logs every run at INFO; with the 20-second poll for "Jetzt abholen" that floods the log.
# The cycle logs its own start and end (D-042).
logging.getLogger("apscheduler").setLevel(logging.WARNING)


def build_scheduler(job: SyncJob, interval_minutes: int, analysis: Optional[AnalysisJob] = None,
                    knowledge: Optional[AnalysisJob] = None,
                    documentation: Optional[AnalysisJob] = None) -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone=LOCAL_TZ)
    # max_instances=1: a cycle still running when the next one is due is skipped.
    scheduler.add_job(
        job.run, "interval", minutes=interval_minutes, id="plaud_sync",
        max_instances=1, coalesce=True, next_run_time=now_utc(),
    )
    # "Jetzt abholen" in the web UI (D-041): a request in the database moves the next cycle to now.
    # The cycle job itself runs it, so max_instances=1 still keeps two cycles from overlapping.
    scheduler.add_job(
        lambda: poll_sync_requests(scheduler), "interval", seconds=SYNC_POLL_SECONDS, id="sync_requests",
        max_instances=1, coalesce=True,
    )
    if analysis is not None:
        # Its own job (REQ-007): a long analysis never delays the import cycle; one run at a time.
        scheduler.add_job(
            analysis.run, "interval", minutes=interval_minutes, id="analysis",
            max_instances=1, coalesce=True,
        )
    if knowledge is not None:
        # The lexicon run (REQ-016): its own job too, so it never holds back the import or the analysis.
        scheduler.add_job(
            knowledge.run, "interval", minutes=interval_minutes, id="knowledge",
            max_instances=1, coalesce=True,
        )
    if documentation is not None:
        # The documentation run (REQ-017): one at a time, its tools rely on that.
        scheduler.add_job(
            documentation.run, "interval", minutes=interval_minutes, id="documentation",
            max_instances=1, coalesce=True,
        )
    return scheduler


SYNC_POLL_SECONDS = 20


def poll_sync_requests(scheduler) -> bool:
    try:
        with session_factory() as session:
            if not claim_sync_request(session, now_utc()):
                return False
    except OperationalError as exc:
        # The database is away for a moment (Docker restart, redeploy): one line, the next poll tries again (D-070).
        log.warning("Database not reachable, fetch requests checked again in %d s reason=%s", SYNC_POLL_SECONDS,
                    str(exc.orig or exc).strip().splitlines()[0][:120])
        return False
    log.info("Import requested in the web UI, starting the cycle now")
    scheduler.modify_job("plaud_sync", next_run_time=now_utc())
    return True


def session_factory() -> Session:
    return Session(engine)


def main():
    migrate_schema()
    cfg = load_config()
    log.info(
        "voice-vault v%s (%s) started interval_min=%d delete_enabled=%s",
        os.getenv("APP_VERSION", "0.0"), os.getenv("GIT_COMMIT", "unknown"),
        cfg.import_interval_minutes, cfg.delete_enabled,
    )
    if not cfg.delete_enabled:
        log.warning("Shadow mode: nothing is deleted at Plaud (PLAUD_DELETE_ENABLED=false)")
    redaction.log_status(redaction.settings(cfg), "app")
    client = build_client(cfg, session_factory)
    job = SyncJob(cfg, client, session_factory)
    analysis = build_analysis_job(cfg, session_factory)
    knowledge = build_knowledge_job(cfg, session_factory)
    documentation = build_documentation_job(cfg, session_factory)
    build_scheduler(job, cfg.import_interval_minutes, analysis, knowledge, documentation).start()


if __name__ == "__main__":
    main()
