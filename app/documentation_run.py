"""The documentation run (REQ-017, D-091): the analysis loop of REQ-007 with its own instructions, tools and
recordings. A run works one recording into its document, the oldest first."""
import datetime as dt
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

import documentation_tools
import recording_service
from analysis_service import MAX_ATTEMPTS, Routine, Settings, failed_attempts
from database import Recording
from documentation_intake import DOCUMENTATION as PURPOSE
from documentation_service import RUN_KIND
from llm_client import DOCUMENTATION_PROMPT

log = logging.getLogger(__name__)


def pick_recordings(session: Session, now: dt.datetime, settings: Settings) -> list:
    """The oldest recording that belongs to a document, is not worked in yet and is stable (criterion 8)."""
    attempts = failed_attempts(session, now, RUN_KIND)
    rows = session.scalars(select(Recording).where(
        Recording.purpose == PURPOSE, Recording.document_id.is_not(None), Recording.documented_at.is_(None),
        Recording.discarded_at.is_(None)).order_by(Recording.started_at, Recording.id)).all()
    held = [r.id for r in rows if attempts.get(r.id, 0) >= MAX_ATTEMPTS]
    if held:
        log.info("Documentation skips recordings that failed %d times within 24 h ids=%s", MAX_ATTEMPTS, held)
    ready = [r.id for r in rows if r.id not in held and
             recording_service.recording_state(r, now, settings.stability_minutes) != recording_service.STATE_WAITING]
    return ready[:settings.max_recordings]


DOCUMENTATION = Routine(RUN_KIND, DOCUMENTATION_PROMPT, documentation_tools.TOOLSET, Recording.documented_at,
                        pick_recordings)
