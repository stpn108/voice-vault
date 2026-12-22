"""The lexicon run (REQ-016, D-090): the analysis loop of REQ-007 with its own instructions, tools and recordings.

A run reads the recordings the analysis has finished and the lexicon has not, within the look-back window. Only
when none is left, and the owner started the catch-up, it reads older stored recordings instead (criterion 17).
"""
import datetime as dt
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

import documentation_intake
import knowledge_service
import knowledge_tools
from analysis_service import MAX_ATTEMPTS, Routine, Settings, failed_attempts
from database import Recording
from llm_client import KNOWLEDGE_PROMPT

log = logging.getLogger(__name__)

KIND = "knowledge"


def pick_recordings(session: Session, now: dt.datetime, settings: Settings) -> list:
    """New recordings first; older ones only when none is new and the catch-up runs. Oldest first."""
    since = now - dt.timedelta(days=settings.lookback_days)
    attempts = failed_attempts(session, now, KIND)
    held = {rec_id for rec_id, count in attempts.items() if count >= MAX_ATTEMPTS}
    new = session.scalars(select(Recording.id).where(
        Recording.discarded_at.is_(None), Recording.analyzed_at.is_not(None), Recording.knowledge_at.is_(None),
        documentation_intake.is_conversation(), documentation_intake.recent(since)).order_by(Recording.started_at, Recording.id)).all()
    ready = [rec_id for rec_id in new if rec_id not in held]
    if not ready and knowledge_service.catchup_running(session):
        older = knowledge_service.catchup_ids(session, since, settings.max_recordings + len(held))
        ready = [rec_id for rec_id in older if rec_id not in held]
    if held & set(new):
        log.info("Lexicon skips recordings that failed %d times within 24 h ids=%s", MAX_ATTEMPTS,
                 sorted(held & set(new)))
    return ready[:settings.max_recordings]


KNOWLEDGE = Routine(KIND, KNOWLEDGE_PROMPT, knowledge_tools.TOOLSET, Recording.knowledge_at, pick_recordings)
