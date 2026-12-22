"""Which recordings are documentation (REQ-017 criteria 1 to 7, D-091).

A recording with a single speaker waits for the owner's decision before it is analysed: documentation or an
ordinary recording. "#doku <title>" in the Plaud title decides at once. Only the state on the recording lives
here; the documents are in documentation_service. Imported by import_service, so it must not import services
that import that one.
"""
import datetime as dt
import logging
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from database import Document, Recording
from utils import as_utc

log = logging.getLogger(__name__)

ASK, DOCUMENTATION = "ask", "documentation"  # recordings.purpose; "" is an ordinary recording
TITLE_MAX = 120
_MARK = re.compile(r"^\s*#doku(?!\w)[\s:–-]*(.*)$", re.IGNORECASE | re.DOTALL)


class IntakeError(ValueError):
    """A rejected request. The message is safe to show to the caller."""


def is_solo(segments: list) -> bool:
    """Exactly one speaker label, whatever it says."""
    return len({s["speaker"] for s in segments}) == 1


def marked_title(title: str) -> Optional[str]:
    """The document named after "#doku" ("" if none is named), or None without the mark."""
    found = _MARK.match(title or "")
    return " ".join(found.group(1).split())[:TITLE_MAX].strip() if found else None


def solo_hours(cfg) -> Optional[int]:
    """How long the import lets a solo recording wait, None when there is no documentation run (criterion 8)."""
    return cfg.solo_decision_hours if cfg.documentation_enabled and cfg.anthropic_api_key else None


# --- what the runs pick -----------------------------------------------------------------------------
def is_conversation():
    """SQL condition: for the analysis and the lexicon, neither waiting nor documentation (criterion 7)."""
    return Recording.purpose == ""


def recent(since: dt.datetime):
    """SQL condition: started since then, or released since then after waiting (criterion 3)."""
    return or_(Recording.started_at >= since, Recording.decided_at >= since)


def release_expired(session: Session, now: dt.datetime, everything: bool = False) -> int:
    """Solo recordings nobody decided on in time become ordinary ones; with `everything` all that have a time
    limit, because the documentation run is off. One marked "#doku" without a title has no limit."""
    rows = session.scalars(select(Recording).where(Recording.purpose == ASK, Recording.decide_by.is_not(None))).all()
    due = [r for r in rows if everything or as_utc(r.decide_by) <= now]
    for rec in due:
        _decide(rec, "", "timeout", now)
    if due:
        session.commit()
        log.info("Recordings released to the analysis without a decision ids=%s", [r.id for r in due])
    return len(due)


# --- the decision -----------------------------------------------------------------------------------
def _decide(rec: Recording, purpose: str, by: str, now: dt.datetime) -> None:
    rec.purpose, rec.decided_by, rec.decided_at, rec.decide_by = purpose, by, now, None


def find_document(session: Session, title: str) -> Optional[Document]:
    """Titles match without regard to case and runs of spaces."""
    key = " ".join(title.split()).lower()
    # Compared here, not in SQL: lower() of SQLite leaves umlauts alone.
    return next((d for d in session.scalars(select(Document)) if d.title.lower() == key), None)


def _document(session: Session, title: str, now: dt.datetime) -> Document:
    title = " ".join(title.split())
    if not title or len(title) > TITLE_MAX:
        raise IntakeError(f"title must have 1 to {TITLE_MAX} characters")
    doc = find_document(session, title)
    if doc is None:
        doc = Document(title=title, overview="", created_at=now, updated_at=now)
        session.add(doc)
        session.flush()
        log.info("Document created id=%s", doc.id)
    return doc


def _join(rec: Recording, doc: Document, by: str, now: dt.datetime) -> None:
    _decide(rec, DOCUMENTATION, by, now)
    rec.document_id, rec.documented_at = doc.id, None
    log.info("Recording is documentation id=%s document=%s by=%s", rec.id, doc.id, by)


def on_import(session: Session, rec: Recording, segments: list, *, is_new: bool, now: dt.datetime,
              solo_hours: Optional[int]) -> None:
    """Called for every recording an import cycle read (criteria 1, 4, 5). The caller commits.
    A decision of the owner and a finished analysis are never overruled by a title."""
    undecided = rec.purpose == ASK or (rec.purpose == "" and not rec.decided_by and rec.analyzed_at is None)
    if not undecided:
        return
    title = marked_title(rec.title)
    if title:
        _join(rec, _document(session, title, now), "title", now)
    elif title == "":
        rec.purpose, rec.decide_by = ASK, None
    elif is_new and solo_hours is not None and is_solo(segments):
        rec.purpose, rec.decide_by = ASK, now + dt.timedelta(hours=solo_hours)
        log.info("Recording with one speaker waits for a decision id=%s hours=%d", rec.id, solo_hours)


def _kept(session: Session, recording_id: int) -> Recording:
    rec = session.get(Recording, recording_id)
    if rec is None or rec.discarded_at is not None:
        raise IntakeError(f"no recording with id {recording_id}")
    return rec


def make_documentation(session: Session, now: dt.datetime, recording_id: int, *, document_id: Optional[int] = None,
                       title: str = "") -> Document:
    """The owner puts a recording into a document, a new one with `title` (criteria 2 and 6)."""
    rec = _kept(session, recording_id)
    if rec.document_id is not None and rec.documented_at is not None:
        raise IntakeError("this recording is already worked into a document")
    if title.strip():
        doc = _document(session, title, now)
    else:
        doc = session.get(Document, document_id) if document_id else None
        if doc is None:
            raise IntakeError("pick a document or name a new one")
    _join(rec, doc, "owner", now)
    session.commit()
    return doc


def make_conversation(session: Session, now: dt.datetime, recording_id: int) -> None:
    """The owner wants the ordinary analysis, as long as the recording is not worked into a document."""
    rec = _kept(session, recording_id)
    if rec.purpose == "" or rec.documented_at is not None:
        raise IntakeError("this recording is not waiting for a decision")
    _decide(rec, "", "owner", now)
    rec.document_id = None
    session.commit()
    log.info("Recording released to the analysis by the owner id=%s", rec.id)


# --- what the pages show ----------------------------------------------------------------------------
@dataclass
class Waiting:
    recording: Recording
    hours_left: Optional[int]  # rounded up; None without a limit


def _waiting(now: dt.datetime):
    return (Recording.purpose == ASK, Recording.discarded_at.is_(None),
            or_(Recording.decide_by.is_(None), Recording.decide_by > now))


def waiting_count(session: Session, now: dt.datetime) -> int:
    return session.scalar(select(func.count()).select_from(Recording).where(*_waiting(now)))


def waiting(session: Session, now: dt.datetime) -> list:
    """The recordings that wait for a decision, oldest first."""
    rows = session.scalars(select(Recording).where(*_waiting(now)).order_by(Recording.started_at, Recording.id))
    return [Waiting(r, None if r.decide_by is None else
                    max(1, -int(-(as_utc(r.decide_by) - now).total_seconds() // 3600))) for r in rows]
