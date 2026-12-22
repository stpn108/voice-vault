"""
Reading and discarding stored recordings for the web UI (REQ-002).
All queries are parameterised through SQLAlchemy; the UI never builds SQL.
"""
import base64
import hashlib
import datetime as dt
import logging
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

import documentation_intake
import glossary_service as glossary
from database import Recording, Segment, SyncRequest
from utils import as_utc

log = logging.getLogger(__name__)

PAGE_SIZE = 50

STATE_WAITING = "waiting"
STATE_IMPORTED = "imported"
STATE_VERIFIED = "verified"
STATE_TRASHED = "trashed"
STATE_DELETED = "deleted"


@dataclass
class RecordingRow:
    id: int
    title: str
    started_at: dt.datetime
    duration_ms: int
    state: str
    excerpt: str = ""
    analyzed: bool = False


@dataclass
class Page:
    rows: list
    next_cursor: Optional[str]


def recording_state(rec: Recording, now: dt.datetime, stability_minutes: int) -> str:
    """The one place that names the state of a stored recording."""
    if rec.deleted_at is not None:
        return STATE_DELETED
    if rec.trashed_at is not None:
        return STATE_TRASHED
    unstable = now - as_utc(rec.last_changed_at) < dt.timedelta(minutes=stability_minutes)
    if not rec.is_plaud_processed or unstable:
        return STATE_WAITING
    if rec.verified_at is not None and rec.verified_hash == rec.content_hash:
        return STATE_VERIFIED
    return STATE_IMPORTED


MAX_ID = 2**31 - 1


def encode_cursor(started_at: dt.datetime, recording_id: int) -> str:
    raw = f"{as_utc(started_at).isoformat()}|{recording_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str) -> tuple:
    """Return (started_at, id). Raises ValueError for anything that is not our cursor."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        stamp, rec_id = raw.split("|")
        started_at, rec_id = as_utc(dt.datetime.fromisoformat(stamp)), int(rec_id)
        if not 0 < rec_id < MAX_ID:
            raise ValueError("id out of range")
        return started_at, rec_id
    except (ValueError, TypeError, UnicodeError, OverflowError) as exc:
        raise ValueError("invalid cursor") from exc


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _visible():
    return Recording.discarded_at.is_(None)


EXCERPT_CHARS = 240
_MARKDOWN_PREFIX = re.compile(r"^\s*(?:#{1,6}\s+|>+\s*|[-*+]\s+|\d+[.)]\s+)+(?:\[[ xX]\]\s*)?")
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MARKDOWN_MARKS = re.compile(r"\*\*|__|`")


def make_excerpt(text: str, max_chars: int = EXCERPT_CHARS) -> str:
    """The start of a summary as plain text: markdown marks removed, lines joined, cut at a word."""
    parts = []
    for line in text.splitlines():
        line = _MARKDOWN_LINK.sub(r"\1", line)
        line = _MARKDOWN_PREFIX.sub("", line)
        line = " ".join(_MARKDOWN_MARKS.sub("", line).split())
        if line:
            parts.append(line)
    cleaned = " \u00b7 ".join(parts)
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars].rstrip()
    if " " in cut and cleaned[max_chars] != " ":  # do not stop in the middle of a word
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" \u00b7,;:-") + "\u2026"


def list_recordings(session: Session, now: dt.datetime, stability_minutes: int,
                    query: str = "", cursor: Optional[str] = None, limit: int = PAGE_SIZE,
                    since: Optional[dt.datetime] = None, until: Optional[dt.datetime] = None,
                    unanalyzed_only: bool = False) -> Page:
    """Newest first, keyset paging (no offset), optional case-insensitive search.

    `since` is inclusive, `until` exclusive, both compared with the start of the recording.
    """
    limit = min(max(limit, 1), PAGE_SIZE)
    stmt = select(Recording).where(_visible())
    if unanalyzed_only:
        stmt = stmt.where(Recording.analyzed_at.is_(None), documentation_intake.is_conversation())  # REQ-017
    if since is not None:
        stmt = stmt.where(Recording.started_at >= as_utc(since))
    if until is not None:
        stmt = stmt.where(Recording.started_at < as_utc(until))
    query = query.strip()
    if query:
        conditions = []
        for spelling in glossary.variants(session, query):  # every spelling of a known term (D-062)
            pattern = _like_pattern(spelling)
            conditions += [Recording.title.ilike(pattern, escape="\\"), Recording.summary.ilike(pattern, escape="\\"),
                           exists().where(Segment.recording_id == Recording.id, Segment.text.ilike(pattern, escape="\\"))]
        stmt = stmt.where(or_(*conditions))
    if cursor:
        started_at, rec_id = decode_cursor(cursor)
        stmt = stmt.where(or_(
            Recording.started_at < started_at,
            and_(Recording.started_at == started_at, Recording.id < rec_id),
        ))
    stmt = stmt.order_by(Recording.started_at.desc(), Recording.id.desc()).limit(limit + 1)
    found = session.scalars(stmt).all()
    page = found[:limit]
    next_cursor = encode_cursor(page[-1].started_at, page[-1].id) if len(found) > limit else None
    rows = [
        RecordingRow(r.id, r.title, as_utc(r.started_at), r.duration_ms,
                     recording_state(r, now, stability_minutes), make_excerpt(r.summary), r.analyzed_at is not None)
        for r in page
    ]
    return Page(rows, next_cursor)


def get_detail(session: Session, recording_id: int):
    """Return (recording, segments) or None if it does not exist or was discarded."""
    rec = session.get(Recording, recording_id)
    if rec is None or rec.discarded_at is not None:
        return None
    segments = session.scalars(
        select(Segment).where(Segment.recording_id == rec.id).order_by(Segment.idx)
    ).all()
    return rec, segments


def get_segments(session: Session, recording_id: int, offset: int, limit: int) -> list:
    """A slice of one recording's transcript, in order."""
    return session.scalars(
        select(Segment).where(Segment.recording_id == recording_id)
        .order_by(Segment.idx).offset(offset).limit(limit)
    ).all()


def discard(session: Session, recording_id: int, now: dt.datetime) -> bool:
    """Remove all content and keep a tombstone so the import never fetches it again.

    The hashes and verification stay: they record that the content was verified before
    it was discarded, which the deletion pipeline relies on for a recording already trashed.
    """
    rec = session.get(Recording, recording_id)
    if rec is None or rec.discarded_at is not None:
        return False
    session.query(Segment).filter(Segment.recording_id == rec.id).delete()
    rec.title = ""
    rec.summary = ""
    rec.segment_count = 0
    rec.discarded_at = now
    session.commit()
    log.info("Recording discarded plaud_id=%s", rec.plaud_id)
    return True


def _older_than(days: int, now: dt.datetime):
    return and_(_visible(), Recording.started_at < now - dt.timedelta(days=days))


def older_than_ids(session: Session, days: int, now: dt.datetime) -> list:
    return sorted(session.scalars(select(Recording.id).where(_older_than(days, now))).all())


def count_older_than(session: Session, days: int, now: dt.datetime) -> int:
    return len(older_than_ids(session, days, now))


def ids_fingerprint(ids: list) -> str:
    """Names the exact set the owner looked at, not only how many it had."""
    return hashlib.sha256(",".join(str(i) for i in ids).encode()).hexdigest()[:16]


def discard_ids(session: Session, ids: list, now: dt.datetime) -> int:
    return sum(1 for rec_id in ids if discard(session, rec_id, now))


# --- "fetch now" (D-041, D-045) ----------------------------------------------------------------------
SYNC_REQUEST_GAP = dt.timedelta(minutes=2)  # one request per two minutes is enough; more would only queue up
SYNC_REQUEST_STALE = dt.timedelta(minutes=10)  # an unfinished request older than this is given up (app down?)


def _open(request: SyncRequest, now: dt.datetime) -> bool:
    return request.finished_at is None and as_utc(request.requested_at) > now - SYNC_REQUEST_STALE


def request_sync(session: Session, now: dt.datetime) -> bool:
    """Ask the app container for an import cycle now. False if one is running or was asked for a moment ago."""
    last = last_sync_request(session)
    if last is not None and (_open(last, now) or as_utc(last.requested_at) > now - SYNC_REQUEST_GAP):
        return False
    session.add(SyncRequest(requested_at=now))
    session.commit()
    log.info("Import requested by the owner")
    return True


def claim_sync_request(session: Session, now: dt.datetime) -> bool:
    """Called by the scheduler: True once per open request, which is then marked as started."""
    pending = session.scalars(select(SyncRequest).where(SyncRequest.started_at.is_(None))
                              .order_by(SyncRequest.id)).all()
    for request in pending:
        request.started_at = now
    session.commit()
    return bool(pending)


def finish_sync_requests(session: Session, now: dt.datetime, new_recordings: int) -> None:
    """Called at the end of every cycle: the requests it served are done."""
    for request in session.scalars(select(SyncRequest).where(SyncRequest.started_at.is_not(None),
                                                             SyncRequest.finished_at.is_(None))):
        request.finished_at = now
        request.new_recordings = new_recordings
    session.commit()


def last_sync_request(session: Session):
    return session.scalars(select(SyncRequest).order_by(SyncRequest.id.desc()).limit(1)).first()


def sync_state(session: Session, now: dt.datetime) -> dict:
    """What the recordings page shows: idle, waiting (not picked up yet), running or done."""
    last = last_sync_request(session)
    if last is None:
        return {"state": "idle", "new": 0}
    if last.finished_at is not None:
        return {"state": "done", "new": last.new_recordings}
    if not _open(last, now):
        return {"state": "idle", "new": 0}
    return {"state": "running" if last.started_at else "waiting", "new": 0}
