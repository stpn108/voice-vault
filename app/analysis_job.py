"""
Scheduled adapter for the server-side analysis (REQ-007, D-072), the lexicon run (REQ-016, D-090) and the
documentation run (REQ-017, D-091).
The scheduler in main.py calls AnalysisJob.run(); the work is in analysis_service, knowledge_run and
documentation_run.
"""
import datetime as dt
import logging
from typing import Callable, Optional

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import redaction
from analysis_service import ANALYSIS, Routine, Settings, run_analysis
from config import Config
from documentation_run import DOCUMENTATION
from knowledge_run import KNOWLEDGE
from llm_client import build_client
from notify import send_mail
from utils import now_utc

log = logging.getLogger(__name__)


class AnalysisJob:
    def __init__(self, cfg: Config, llm, session_factory: Callable[[], Session],
                 notifier: Callable[[Config, str, str], bool] = send_mail,
                 now_fn: Callable[[], dt.datetime] = now_utc, routine: Routine = ANALYSIS,
                 settings: Optional[Settings] = None, name: str = "analysis"):
        self._cfg = cfg
        self._llm = llm
        self._session_factory = session_factory
        self._notifier = notifier
        self._now_fn = now_fn
        self._routine = routine
        self._name = name  # in the log and the mail: "analysis", "lexicon" or "documentation"
        self._settings = settings or Settings(cfg.stability_minutes, cfg.analysis_lookback_days,
                                              cfg.analysis_max_recordings, cfg.analysis_max_requests,
                                              redaction.settings(cfg), cfg.documentation_enabled)
        self._last_mail_date: Optional[dt.date] = None

    def _notify_once_a_day(self, subject: str, body: str) -> None:
        today = self._now_fn().date()
        if self._last_mail_date != today:
            self._last_mail_date = today
            self._notifier(self._cfg, subject, body)

    def run(self) -> None:
        try:
            result = run_analysis(self._session_factory, self._llm, self._now_fn, self._settings, self._routine)
        except OperationalError as exc:
            # The database is away for a moment (D-070): one line, the next run tries again.
            log.warning("Database not reachable, %s tried again in the next run reason=%s", self._name,
                        str(exc.orig or exc).strip().splitlines()[0][:120])
            return
        except Exception as exc:  # noqa: BLE001 - the scheduler would only log it; tell the owner
            log.exception("%s run aborted: unexpected %s", self._name.capitalize(), type(exc).__name__)
            self._notify_once_a_day(f"voice-vault: {self._name} failed",
                                    f"The {self._name} stopped with {type(exc).__name__}. "
                                    "Look at the logs of the app service.")
            return
        if result is not None and result.status != "ok":
            self._notify_once_a_day(
                f"voice-vault: {self._name} failed",
                f"{self._name.capitalize()} run {result.run_id} ended with status {result.status} ({result.error}). "
                f"Recordings not marked done ({sorted(set(result.recording_ids) - set(result.done_ids))}) "
                "come again in the next run; after two failed runs they wait 24 hours. "
                "Look at the logs of the app service.",
            )


def build_analysis_job(cfg: Config, session_factory: Callable[[], Session]) -> Optional[AnalysisJob]:
    """The job, or None when no API key is configured (REQ-007 criterion 1)."""
    llm = build_client(cfg.anthropic_api_key, cfg.analysis_model, cfg.analysis_effort)
    if llm is None:
        log.info("Analysis off: ANTHROPIC_API_KEY is not set")
        return None
    log.info("Analysis on model=%s effort=%s every %d min, at most %d recordings and %d requests per run",
             cfg.analysis_model, cfg.analysis_effort, cfg.import_interval_minutes, cfg.analysis_max_recordings,
             cfg.analysis_max_requests)
    return AnalysisJob(cfg, llm, session_factory)


def build_knowledge_job(cfg: Config, session_factory: Callable[[], Session]) -> Optional[AnalysisJob]:
    """The lexicon run (REQ-016 criterion 1), or None when it is switched off or no API key is configured."""
    if not cfg.knowledge_enabled:
        log.info("Lexicon off: KNOWLEDGE_ENABLED is false")
        return None
    llm = build_client(cfg.anthropic_api_key, cfg.analysis_model, cfg.analysis_effort)
    if llm is None:
        log.info("Lexicon off: ANTHROPIC_API_KEY is not set")
        return None
    log.info("Lexicon on model=%s effort=%s every %d min, at most %d recordings and %d requests per run",
             cfg.analysis_model, cfg.analysis_effort, cfg.import_interval_minutes, cfg.knowledge_max_recordings,
             cfg.knowledge_max_requests)
    settings = Settings(cfg.stability_minutes, cfg.analysis_lookback_days, cfg.knowledge_max_recordings,
                        cfg.knowledge_max_requests, redaction.settings(cfg))
    return AnalysisJob(cfg, llm, session_factory, routine=KNOWLEDGE, settings=settings, name="lexicon")


def build_documentation_job(cfg: Config, session_factory: Callable[[], Session]) -> Optional[AnalysisJob]:
    """The documentation run (REQ-017 criterion 8), or None when it is switched off or no API key is configured."""
    if not cfg.documentation_enabled:
        log.info("Documentation off: DOCUMENTATION_ENABLED is false")
        return None
    llm = build_client(cfg.anthropic_api_key, cfg.analysis_model, cfg.analysis_effort)
    if llm is None:
        log.info("Documentation off: ANTHROPIC_API_KEY is not set")
        return None
    log.info("Documentation on model=%s effort=%s every %d min, one recording and at most %d requests per run",
             cfg.analysis_model, cfg.analysis_effort, cfg.import_interval_minutes, cfg.documentation_max_requests)
    settings = Settings(cfg.stability_minutes, cfg.analysis_lookback_days, 1, cfg.documentation_max_requests,
                        redaction.settings(cfg))
    return AnalysisJob(cfg, llm, session_factory, routine=DOCUMENTATION, settings=settings, name="documentation")
