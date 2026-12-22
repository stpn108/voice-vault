"""
Import (REQ-001): copy processed Plaud recordings into the database and verify
the stored copy by reading it back.
"""
import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

import documentation_intake
import redaction
from database import Recording, Segment
from plaud_client import MIN_PLAUSIBLE_START_MS, PlaudAuthError, PlaudClient, PlaudError, PlaudRecording
from utils import now_utc, from_epoch_ms

log = logging.getLogger(__name__)


@dataclass
class ImportStats:
    imported: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    verified: int = 0
    # What this cycle saw at Plaud and verified; the deletion step trashes nothing else (D-019).
    waiting_for_names: int = 0
    secret: int = 0
    seen: set = field(default_factory=set, repr=False)
    confirmed: set = field(default_factory=set, repr=False)


SECRET_PREFIX = "#secret"  # recordings whose title starts with this stay at Plaud only (D-046)


def is_secret(title: str) -> bool:
    return (title or "").lstrip().lower().startswith(SECRET_PREFIX)


# Secret recordings already named in the log since the process started; later cycles only count them (D-056).
_secret_logged: set = set()


def _note_secret(stats: "ImportStats", item, start_ms: int) -> None:
    stats.secret += 1
    stats.skipped += 1
    if item.plaud_id in _secret_logged:
        return
    _secret_logged.add(item.plaud_id)
    started = from_epoch_ms(start_ms).isoformat() if start_ms else "unknown"
    # The title is not logged: whoever marks a recording secret will not want the rest of it in a log.
    log.info("New secret recording, left at Plaud and never downloaded plaud_id=%s started=%s", item.plaud_id, started)


def clean_text(value) -> str:
    """Text the database and the hash can take: no NUL characters, no lone surrogates."""
    return str(value).replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def normalize_segments(raw_segments: list[dict]) -> list[dict]:
    """Reduce Plaud utterances to the fields we store."""
    return [
        {
            "speaker": clean_text(s.get("speaker") or s.get("original_speaker") or "")[:255],
            "start_ms": _int_or_none(s.get("start_time")),
            "end_ms": _int_or_none(s.get("end_time")),
            "text": clean_text(s.get("content") or ""),
        }
        for s in raw_segments
    ]


def _int_or_none(value):
    """A whole number of milliseconds that fits the column; anything else (NaN, huge) is unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (value != value or abs(value) == float("inf")):
        return None
    number = int(value)
    return number if 0 <= number < 2**31 else None


# What Plaud calls a speaker before the owner has given a name: "Speaker 2", "Sprecher 1", or nothing.
UNNAMED_SPEAKER = re.compile(r"^\s*(speaker|sprecher(in)?|redner(in)?|spk|teilnehmer(in)?|unknown|unbekannt)?[\s_\-#]*\d*\s*$",
                             re.IGNORECASE)


def speaker_counts(segments: list[dict]) -> tuple:
    """(named, total) over the different speaker labels of a transcript."""
    labels = {s["speaker"] for s in segments}
    return sum(1 for label in labels if not UNNAMED_SPEAKER.match(label)), len(labels)


def unnamed_labels(segments: list[dict]) -> list:
    """The labels that do not count as a name ("Speaker 2"), for the log. Real names are never logged."""
    return sorted({s["speaker"] or "(empty)" for s in segments if UNNAMED_SPEAKER.match(s["speaker"])})[:10]


def speakers_named_enough(segments: list[dict], percent: int) -> bool:
    """At least `percent` of the speakers carry a real name (0 switches the check off)."""
    named, total = speaker_counts(segments)
    return percent <= 0 or (total > 0 and named * 100 >= percent * total)


def has_content(summary: str, segments: list[dict]) -> bool:
    """A summary and at least one utterance with real text; empty strings are not a transcript."""
    return bool(summary.strip()) and any(s["text"].strip() for s in segments)


def looks_truncated(segments: list[dict], duration_ms: int) -> bool:
    """A long recording whose transcript ends in its first third: probably cut off."""
    ends = [s["end_ms"] for s in segments if s["end_ms"] is not None]
    return bool(ends) and duration_ms >= 120_000 and max(ends) < duration_ms * 0.3


def compute_content_hash(summary: str, segments: list[dict]) -> str:
    """The single definition of "same content": summary plus normalized segments."""
    blob = json.dumps({"summary": summary, "segments": segments}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _stored_segments(session: Session, recording_id: int) -> list[dict]:
    rows = session.scalars(
        select(Segment).where(Segment.recording_id == recording_id).order_by(Segment.idx)
    ).all()
    return [
        {"speaker": r.speaker, "start_ms": r.start_ms, "end_ms": r.end_ms, "text": r.text}
        for r in rows
    ]


def verify_import(session: Session, plaud_id: str, expected_hash: str, expected_count: int,
                  now: dt.datetime) -> bool:
    """Commit, drop cached state, read the rows back and compare hash and segment count."""
    session.commit()
    session.expire_all()
    rec = session.scalar(select(Recording).where(Recording.plaud_id == plaud_id))
    if rec is None:
        log.error("Verification failed plaud_id=%s reason=row_missing", plaud_id)
        return False
    stored = _stored_segments(session, rec.id)
    stored_hash = compute_content_hash(rec.summary, stored)
    if not stored or not rec.summary or len(stored) != expected_count or stored_hash != expected_hash:
        log.error(
            "Verification failed plaud_id=%s segments_stored=%d segments_expected=%d hash_match=%s",
            plaud_id, len(stored), expected_count, stored_hash == expected_hash,
        )
        return False
    rec.verified_hash = stored_hash
    rec.verified_at = now
    session.commit()
    return True


def import_recording(session: Session, client: PlaudClient, item: PlaudRecording,
                     now: dt.datetime, stats: ImportStats, min_named_percent: int = 0,
                     naming_wait_days: int = 7, privacy: redaction.Settings = redaction.Settings(),
                     solo_hours: Optional[int] = None) -> None:
    if is_secret(item.title):
        # Marked secret by the owner: not downloaded, not stored, and therefore never deleted at Plaud.
        _note_secret(stats, item, item.start_ms)
        return
    existing = session.scalar(select(Recording).where(Recording.plaud_id == item.plaud_id))
    if existing is not None and existing.trashed_at is not None and existing.deleted_at is None:
        # Listed outside the Plaud trash again: the owner restored it there. It must not be deleted for good.
        existing.trashed_at = None
        session.commit()
        log.warning("Recording is back outside the Plaud trash, permanent delete cancelled plaud_id=%s", item.plaud_id)
    elif existing is not None and existing.deleted_at is not None:
        # Marked as deleted, but Plaud still lists it (D-042): the delete did not happen. Forget it, so
        # the recording is imported, verified and deleted again like any other.
        existing.trashed_at = existing.deleted_at = None
        session.commit()
        log.warning("Recording marked as deleted is still at Plaud, deleting it again later plaud_id=%s", item.plaud_id)
    if existing is not None and existing.discarded_at is not None:
        # Discarded in the UI (REQ-002): never fetch or store it again.
        stats.skipped += 1
        return
    detail = client.get_detail(item.plaud_id)
    if is_secret(detail.title):
        # The list may lag behind a rename; the detail is metadata only, no content was fetched yet.
        stats.seen.discard(item.plaud_id)
        _note_secret(stats, item, detail.start_ms or item.start_ms)
        return
    if not detail.is_processed:
        if existing is not None and existing.is_plaud_processed:
            existing.is_plaud_processed = False
            session.commit()
        stats.skipped += 1
        log.info("Recording not processed yet plaud_id=%s", item.plaud_id)
        return

    raw_segments = client.fetch_segments(detail)
    summary = client.fetch_summary(detail)
    summary = clean_text(summary)
    segments = normalize_segments(raw_segments)
    if not has_content(summary, segments):
        # Doubt means no import and therefore no deletion (D-003). Empty strings count as empty:
        # a renamed key in Plaud's answer must not look like a finished transcript.
        stats.skipped += 1
        log.warning(
            "Recording processed but transcript or summary has no text plaud_id=%s segments=%d summary_chars=%d",
            item.plaud_id, len(segments), len(summary.strip()),
        )
        return

    start_ms = detail.start_ms or item.start_ms
    if start_ms < MIN_PLAUSIBLE_START_MS or start_ms > (now.timestamp() + 86400) * 1000:
        # 0 or garbage would make the recording look decades old and pass the age gate at once.
        raise PlaudError(f"implausible start time for {item.plaud_id}")
    started = from_epoch_ms(start_ms)
    duration = detail.duration_ms or item.duration_ms
    ended = started + dt.timedelta(milliseconds=duration)

    # With a single speaker there is nobody to tell apart: no waiting for a name (REQ-017, D-091).
    if not documentation_intake.is_solo(segments) and not speakers_named_enough(segments, min_named_percent):
        named, total = speaker_counts(segments)
        if now - ended < dt.timedelta(days=naming_wait_days):
            # The owner names the speakers in Plaud. After the import the recording is deleted there, so
            # the names should be in place first. Nothing is stored and nothing is deleted while waiting.
            stats.waiting_for_names += 1
            stats.skipped += 1
            log.info("Waiting for speaker names plaud_id=%s named=%d of %d, need %d%%, waiting at most %d days, "
                     "unnamed: %s", item.plaud_id, named, total, min_named_percent, naming_wait_days,
                     ", ".join(unnamed_labels(segments)))
            return
        # Waited long enough (D-024): import with the names there are; the deletion follows as usual.
        log.warning("Speaker naming time is over, importing anyway plaud_id=%s named=%d of %d",
                    item.plaud_id, named, total)

    # The company name and surnames are replaced before anything is stored or hashed (REQ-012, REQ-015): the
    # read-back and the deletion at Plaud work on the stored text. Speakers first, so the texts know them.
    redactor = redaction.Redactor(session, privacy)
    for seg in segments:
        seg["speaker"] = redactor.name(seg["speaker"])[:255]
    for seg in segments:
        seg["text"] = redactor.text(seg["text"])
    summary = redactor.text(summary)
    title = redactor.text(detail.title or item.title)
    content_hash = compute_content_hash(summary, segments)

    if existing is None:
        rec = Recording(
            plaud_id=item.plaud_id, title=title, started_at=started, ended_at=ended,
            duration_ms=duration, summary=summary, segment_count=len(segments),
            content_hash=content_hash, is_plaud_processed=True, last_changed_at=now,
        )
        session.add(rec)
        session.flush()
        _replace_segments(session, rec.id, segments)
        stats.imported += 1
    elif existing.content_hash != content_hash:
        existing.title, existing.started_at, existing.ended_at = title, started, ended
        existing.duration_ms, existing.summary = duration, summary
        existing.segment_count, existing.content_hash = len(segments), content_hash
        existing.is_plaud_processed, existing.last_changed_at = True, now
        existing.verified_hash = existing.verified_at = None
        _replace_segments(session, existing.id, segments)
        stats.updated += 1
        log.info("Recording changed at Plaud, re-imported plaud_id=%s", item.plaud_id)
    else:
        # Same content: metadata may still be corrected (e.g. a duration that was 0 while
        # the recording was uploading). This does not restart the stability window.
        existing.title, existing.is_plaud_processed = title, True
        existing.started_at, existing.ended_at, existing.duration_ms = started, ended, duration
        stats.unchanged += 1

    session.flush()
    current = session.scalar(select(Recording).where(Recording.plaud_id == item.plaud_id))
    documentation_intake.on_import(session, current, segments, is_new=existing is None, now=now, solo_hours=solo_hours)
    session.commit()
    suspicious = looks_truncated(segments, duration)
    if suspicious:
        # Stored for reading, but never verified and therefore never deleted at Plaud.
        log.warning("Transcript ends far before the recording does, not verifying plaud_id=%s", item.plaud_id)
    current = session.scalar(select(Recording).where(Recording.plaud_id == item.plaud_id))
    if not suspicious and current.verified_hash != content_hash:
        if verify_import(session, item.plaud_id, content_hash, len(segments), now):
            stats.verified += 1
    final = session.scalar(select(Recording).where(Recording.plaud_id == item.plaud_id))
    if not suspicious and final.verified_hash == content_hash:
        stats.confirmed.add(item.plaud_id)


def _replace_segments(session: Session, recording_id: int, segments: list[dict]) -> None:
    session.query(Segment).filter(Segment.recording_id == recording_id).delete()
    session.add_all(
        Segment(recording_id=recording_id, idx=i, **seg) for i, seg in enumerate(segments)
    )


def run_import(session_factory: Callable[[], Session], client: PlaudClient,
               now_fn: Callable[[], dt.datetime] = now_utc, min_named_percent: int = 0,
               naming_wait_days: int = 7, privacy: redaction.Settings = redaction.Settings(),
               solo_hours: Optional[int] = None) -> ImportStats:
    """Import every recording still at Plaud. A PlaudAuthError aborts the run. `solo_hours`: how long a new
    recording with one speaker waits for the owner's decision (REQ-017), None for not at all."""
    stats = ImportStats()
    items = client.list_recordings()
    # Secret recordings are invisible to the deletion as well: it never touches them at Plaud (D-046).
    stats.seen = {item.plaud_id for item in items if not is_secret(item.title)}
    log.info("Plaud list recordings=%d", len(items))
    for item in items:
        with session_factory() as session:
            try:
                import_recording(session, client, item, now_fn(), stats, min_named_percent, naming_wait_days, privacy,
                                 solo_hours)
            except PlaudAuthError:
                raise
            except PlaudError as exc:
                session.rollback()
                stats.failed += 1
                log.error("Import failed plaud_id=%s reason=%s", item.plaud_id, exc)
            except Exception as exc:  # noqa: BLE001 - one odd recording must not stop the others
                session.rollback()
                stats.failed += 1
                log.error("Import failed plaud_id=%s reason=unexpected %s", item.plaud_id, type(exc).__name__)
    log.info("Import done %s", stats)
    return stats
